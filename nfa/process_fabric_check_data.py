#!/usr/bin/env python3
"""
Fabric-Check analyzer for NFA.

Link-level consistency checks between connected neighbor ports:

    mtu-mismatch          running MTU differs between the two ends of a link
    speed-mismatch        negotiated speed differs between the two ends
    fec-mismatch          active FEC encoding differs between the two ends
    autoneg-mismatch      auto-negotiation setting differs between the ends
    config-mtu-mismatch   a port's running MTU differs from its configured
                          NVUE `link mtu` value
    vlan-missing          the bridge lacks a VLAN that the configuration of
                          the switch gives the port, seen in two scans
    maintenance-mode      somebody put the switch into maintenance mode, seen
                          in two scans
    address-missing, ...  a switch does otherwise than its own configuration
                          says (not_as_configured.py), seen in two scans
    not-the-same          the gateway, its MAC, the subnet or the VRF of a VNI, or
                          the L3VNI of a VRF, is another one on some switches
    used-twice            a router ID, a VTEP address or a link net that two
                          switches or links have

Data comes from the LLDP neighbor sidecar (lldp-results/lldp_neighbors.json),
whose `ports` map carries per-port oper/speed/mtu (sysfs) plus best-effort
fec/autoneg (ethtool, carrier-up ports) collected during the LLDP stage and
whose `bridge_vlans` the ports that lack a VLAN, `maintenance` the switches
in maintenance mode and `own_state` what each differs in from its own files, and
from the collected NVUE command exports ($WEB_ROOT/configs/<host>.txt) for
configured MTU.

Local-only analyzer: no remote collection of its own.

Outputs (all under monitor-results/)
    fabric-check-analysis.html          report page
    summary/fabric-check-summary.json   dashboard summary
    export/fabric-check.{json,csv}      public export

Copyright (c) 2024 LLDPq Project - MIT License
"""

import html
import json
import os
import re
import sys
import tempfile
import time

import export_artifacts
from report_time import local_time

try:
    from lldp_report import matches_lldp_scan, parse_lldp_report
    from topology_edges import DeviceNameResolver, disputed_ports, is_eth0
    from parse_devices import get_all_devices, load_devices_yaml
    import not_as_configured
    import same_everywhere
except ImportError:  # Source-tree imports used by unit tests.
    from nfa.lldp_report import matches_lldp_scan, parse_lldp_report
    from nfa.topology_edges import DeviceNameResolver, disputed_ports, is_eth0
    from nfa.parse_devices import get_all_devices, load_devices_yaml
    from nfa import not_as_configured, same_everywhere

RESULT_DIR = "monitor-results"
OUTPUT_HTML = "fabric-check-analysis.html"

# `nv config show -o commands` compacts interface lists: "swp1-48,swp50",
# "swp1-8,33-34" (a bare number inherits the name before it), "swp41-44s0"
# (a range in front of the breakout suffix), "swp1-4s0-1" (two ranges).
_NV_MTU_RE = re.compile(r"^nv set interface (\S+) link mtu (\d+)\s*$")
# 802.1X can put a port into the VLAN that a RADIUS server names.
_NV_DOT1X_RE = re.compile(r"^nv set interface (\S+) dot1x\b")
# Files that somebody writes by hand on purpose: NVUE leaves them alone
_NV_LEFT_ALONE_RE = re.compile(r"^nv set system config apply (?:ignore (/\S+)|overwrite (controlled))\s*$")
# name + first-last, optionally followed by a breakout leg or a range of legs
_RANGE_TOKEN_RE = re.compile(r"^(.*?)(\d+)-(\d+)(?:s(\d+)(?:-(\d+))?)?$")
_RANGE_EXPANSION_CAP = 4096
# The LLDP stage republishes the sidecar with every pipeline run. Past this
# age it has stopped (SKIP_LLDP, a failing stage), and the page would keep
# presenting an old picture as the current one.
WIRING_DATA_MAX_AGE_SEC = 2 * 3600
# A mismatch stays open while its link cannot be compared, because a gap
# proves no repair. The wait ends after a day.
UNVERIFIED_MAX_AGE_SEC = 24 * 3600
# Two scans in a row have to see that a port lacks a VLAN, not two looks at the
# moment in which its configuration is applied.
SECOND_LOOK_SEC = 240
# What the configurations say, which are collected twice a day
CONFIG_CHECKS = ("not-the-same", "used-twice")
# A configuration that could not be collected any more is not held against the others
CONFIG_MAX_AGE_SEC = 26 * 3600
# What a unit of `nv set maintenance unit` does to the switch
MAINTENANCE = {"all-interfaces": "all of its ports are shut"}
ROUTED_AROUND = "the other switches route around it, while its sessions stay up"


def _atomic_write(path, content):
    """Write text to *path* atomically (tempfile + fsync + os.replace).

    A concurrent web reader (or a mid-write kill) never observes a truncated
    or empty file. Local copy of the repo-wide pattern; a per-file helper is
    used deliberately so parallel fixers do not collide on a shared module.
    """
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=directory
    )
    try:
        # Web-served output: nginx must always retain read access, so lift
        # mkstemp's private 0600 (and any inherited restrictive mode).
        mode = (os.stat(path).st_mode & 0o7777) if os.path.exists(path) else 0o664
        os.fchmod(fd, mode | 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        dfd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def get_configs_dir():
    """Resolve the collected-config directory ($WEB_ROOT/configs)."""
    override = os.environ.get("NFA_FABRIC_CHECK_CONFIGS_DIR")
    if override:
        return override
    web_root = "/var/www/html"
    try:
        with open("/etc/nfa.conf", "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line.startswith("WEB_ROOT="):
                    candidate = re.split(r"\s#", line.split("=", 1)[1])[0].strip().strip('"').strip("'")
                    if candidate:
                        web_root = candidate
                    break
    except OSError:
        pass
    return os.path.join(web_root, "configs")


def has_lossless_class(device):
    """Whether the collected configuration of a switch gives it a lossless class. Without RoCE, and in its lossy modes, a
    full buffer drops packets as it is meant to. Where no configuration was collected nobody knows, and it is taken for one."""
    try:
        with open(os.path.join(get_configs_dir(), "%s.txt" % device), encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError:
        return True
    return ("nv set " not in text or bool(re.search(r"(?m)^nv set qos (?:pfc|link-pause) ", text))
            or bool(re.search(r"(?m)^nv set qos roce\b", text)) and not re.search(r"(?m)^nv set qos roce (?:mode lossy|enable off|state disabled)", text))


def load_managed_devices(script_dir):
    config = load_devices_yaml(os.path.join(script_dir, "devices.yaml"))
    return [hostname for _addr, _user, hostname, _role in get_all_devices(config)]


def expand_interface_spec(spec):
    """Expand an NVUE compacted interface list into individual port names.

    NVUE writes "swp1-8,33-34" (a bare number inherits the name before it),
    "swp41-44s0" (a range in front of the breakout suffix) and "swp1-4s0-1"
    (two ranges in one name). Only a range in one of those places is a
    range: "bond-r10-12-srv3" is a name.
    """
    ports = []
    prefix = ""
    for token in str(spec).split(","):
        token = token.strip()
        if not token:
            continue
        if token[0].isdigit():
            token = prefix + token
        else:
            prefix = re.match(r"\D*", token).group(0)
        match = _RANGE_TOKEN_RE.match(token)
        if not match:
            ports.append(token)
            continue
        head, start_text, end_text, leg, leg_end = match.groups()

        def numbers(first_text, last_text):
            first, last = int(first_text), int(last_text)
            if last < first:
                return None
            # "bond01-06" keeps its zero padding.
            width = len(first_text) if first_text.startswith("0") else 0
            return [str(number).zfill(width) for number in range(first, last + 1)]

        outer = numbers(start_text, end_text)
        if leg is None:
            legs = [""]
        elif leg_end is None:
            legs = ["s" + leg]
        else:
            inner = numbers(leg, leg_end)
            legs = None if inner is None else ["s" + number for number in inner]
        if outer is None or legs is None \
                or len(outer) * len(legs) > _RANGE_EXPANSION_CAP:
            ports.append(token)
            continue
        ports.extend(head + number + suffix for number in outer for suffix in legs)
    return ports

def parse_configured_mtus(config_text):
    """{port: configured_mtu} from an `nv config show -o commands` export."""
    configured = {}
    for line in config_text.splitlines():
        match = _NV_MTU_RE.match(line.strip())
        if not match:
            continue
        spec, value = match.groups()
        for port in expand_interface_spec(spec):
            configured[port] = int(value)
    return configured


def _few_vlans(text):
    """The first of "101,103-110,...", and the number of VLANs in the rest."""
    ranges = text.split(",")
    more = sum(int(last or first) - int(first) + 1 for first, _, last in (part.partition("-") for part in ranges[6:]))
    return ",".join(ranges[:6]) + (" (+%d more)" % more if more else "")


def format_speed(mbps):
    if not mbps:
        return "N/A"
    if mbps % 1000 == 0:
        return "%dG" % (mbps // 1000)
    return "%dM" % mbps


# Genuine active-FEC encodings as ethtool reports them (casefolded).  Values
# outside this set — "Not-reported", vendor oddities — mean the driver did
# not disclose the running encoding, and comparing them would fabricate
# mismatches on links whose other end reports correctly.
_COMPARABLE_FEC = frozenset(("rs", "llrs", "baser", "fc", "none", "off"))


def _comparable_fec(value):
    """Casefolded FEC encoding, or None when not genuinely comparable."""
    token = str(value or "").casefold()
    if token not in _COMPARABLE_FEC:
        return None
    # "None" and "Off" are driver-dependent spellings of the same state
    # (kernel ETHTOOL_FEC_NONE_BIT vs ETHTOOL_FEC_OFF_BIT): both mean no
    # active FEC, so they must never be reported as a mismatch.  Raw
    # per-side strings stay untouched for display.
    return "off" if token == "none" else token


def _neighbor_claims(neighbors, ambiguous, resolver):
    """Index port claims before checking either direction of a physical cable."""
    advertised = {}
    reverse = {}
    blocked = set()
    for device, ports in neighbors.items():
        if not isinstance(ports, dict):
            continue
        for port, peer in ports.items():
            if not isinstance(peer, dict):
                continue
            remote = str(peer.get("device") or "")
            other = str(peer.get("port") or "")
            if not remote or not other or is_eth0(port) or is_eth0(other):
                continue
            advertised.setdefault(device, {})[port] = [(remote, other)]
            reverse[(resolver.key(device), port)] = (resolver.key(remote), other)
    if isinstance(ambiguous, dict):
        for device, ports in ambiguous.items():
            if not isinstance(ports, dict):
                continue
            for port, candidates in ports.items():
                blocked.add((resolver.key(device), port))
                if not isinstance(candidates, list):
                    continue
                # An ambiguous local port cannot supply a measurement, but
                # its possible peers still dispute other one-way claims.
                for peer in candidates:
                    if not isinstance(peer, dict):
                        continue
                    remote = str(peer.get("device") or "")
                    other = str(peer.get("port") or "")
                    if remote and other and "Unknown" not in (remote, other):
                        advertised.setdefault(device, {}).setdefault(port, []).append((remote, other))
    return reverse, blocked | disputed_ports(advertised, resolver)


def _finding_key(row):
    """A measurement belongs to the same cable regardless of LLDP direction."""
    if row.get("name"):       # the other side of a difference is an example, and another one tomorrow
        return row["check"], ((row["device_a"].casefold(), row["name"]),)
    ends = [(row["device_a"].casefold(), row["port_a"])]
    if row.get("device_b"):
        ends.append((row["device_b"].casefold(), row["port_b"]))
    return row["check"], tuple(sorted(ends))


def _verified_peers(report, scan_id):
    """The neighbor each port really has, as both ends of the cable report it.

    Only from the same collection. Whether the topology plan expects the
    cable (Pass or Fail) says nothing about where it is plugged in.
    """
    if not scan_id:
        return {}
    try:
        with open(report, encoding="utf-8") as handle:
            text = handle.read()
        if f"# NFA LLDP scan: {scan_id}" not in text.splitlines()[:2]:
            return {}
        rows = parse_lldp_report(text).rows
    except (OSError, ValueError):
        return {}
    peers = {}
    for row in rows:
        key = (row.local_device.casefold(), row.local_port)
        if key in peers or row.port_status != "UP":
            peers[key] = None
        else:
            peers[key] = (row.actual_device.casefold(), row.actual_port)
    return {src: dst for src, dst in peers.items()
            if dst and peers.get(dst) == src}


class FabricCheckAnalyzer:
    def __init__(self, result_dir=RESULT_DIR, sidecar_path=None,
                 configs_dir=None, now=None):
        self.result_dir = os.path.abspath(result_dir)
        script_dir = os.path.dirname(os.path.abspath(__file__))
        self.sidecar_path = sidecar_path or os.environ.get(
            "NFA_FABRIC_CHECK_SIDECAR") or os.path.join(
            script_dir, "lldp-results", "lldp_neighbors.json")
        self.configs_dir = configs_dir or get_configs_dir()
        self.now = int(now if now is not None else time.time())
        self.managed_devices = load_managed_devices(script_dir)
        self.findings = []
        self.compared = set()
        self.unverified = set()
        self.unverified_since = {}
        self.open_since = {}        # when each open check was first seen; one that an older version found has 0
        self.vlans_compared_before = False      # what is missing in the first one may be so for weeks: nobody knows since when
        self.vlans_seen = {}        # a port that lacks a VLAN in one scan: when that was, with a minus in the first scan that looks for it
        self.vlans_lacking = {}     # "host port" of a finding: the VLANs
        self.maintenance_seen = {}  # a switch that one scan has seen in maintenance mode: when that was
        self.maintenance_read = 0   # switches that can be put into it: Cumulus 5.13 and later
        self.own_seen = {}          # what one scan has seen a switch do otherwise than its files say: when that was
        self.own_read = set()       # switches that compared themselves with their files
        self.own_read_before = set()
        self.own_faults_before = []
        self.config_looks = {}      # a difference between configurations: when the first and the last of them that had it was collected
        self.configs_compared = set()
        self.scope_changed = False
        self.links_checked = 0
        self.links_conflicting = 0
        self.ports_ambiguous = 0
        self.links_mtu_compared = 0
        self.links_speed_compared = 0
        self.links_fec_compared = 0
        self.links_autoneg_compared = 0
        self.ports_seen = 0
        self.ports_config_compared = 0
        self.ports_vlan_compared = 0
        self.devices_covered = set()
        self.mtu_distribution = {}
        self.sidecar_created = None
        self.sidecar_age = None          # seconds since the sidecar was written
        self.configs_oldest = None       # epoch of the oldest config export read
        self.sidecar_state = "missing"   # missing | legacy | mismatched | ok

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------
    def _previous_checks(self):
        # The summary is published together with the HTML. Keep only identities
        # of open checks there, never stale values in the current findings.
        try:
            with open(os.path.join(self.result_dir, "summary", "fabric-check-summary.json"),
                      encoding="utf-8") as handle:
                summary = json.load(handle)
            # Keep this distinction until the next incident, including
            # across a skipped notification cycle.
            self.scope_changed = bool(summary.get("checks_retired"))
            self.unverified_since = {
                (kind, tuple(tuple(end) for end in ends)): since
                for kind, ends, since in summary.get("unverified_since") or []
                if isinstance(since, int) and since <= self.now
            }
            for kind, ends in summary.get("open_checks") or []:
                self.open_since[kind, tuple(tuple(end) for end in ends)] = 0
            self.open_since.update(
                ((kind, tuple(tuple(end) for end in ends)), since)
                for kind, ends, since in summary.get("open_since") or []
                if isinstance(since, int) and since <= self.now)
            self.vlans_seen = {("vlan-missing", ((host, port),)): since
                               for host, port, since in summary.get("vlans_seen") or []}
            self.maintenance_seen = {("maintenance-mode", ((host, unit),)): since
                                     for host, unit, since in summary.get("maintenance_seen") or []}
            self.own_seen = {(kind, ((host, name),)): since for kind, host, name, since in summary.get("own_seen") or []}
            self.own_read_before = {device.casefold() for device in summary.get("own_read") or []}
            self.own_faults_before = summary.get("own_faults") or []
            self.config_looks = {(kind, ((host, name),)): looks for kind, host, name, *looks in summary.get("config_looks") or []}
            self.vlans_compared_before = "ports_vlan_compared" in summary
            if "open_checks" in summary:
                return {(kind, tuple(tuple(end) for end in ends))
                        for kind, ends in [*summary["open_checks"], *(summary.get("waiting_checks") or [])]}
            # A pre-upgrade summary only contains totals. Its paired export
            # has the devices, ports and metric for each previous mismatch.
            if summary.get("findings_total"):
                with open(os.path.join(self.result_dir, "export", "fabric-check.json"),
                          encoding="utf-8") as handle:
                    return {_finding_key(row) for row in json.load(handle)["rows"]}
        except FileNotFoundError:
            pass
        return set()

    @staticmethod
    def _left_scope(check, managed_fold, inventories, config_ports, peers, vlan_ports):
        """True when the link or rule behind an open check no longer exists.

        Decided by the devices of the check alone: another device that did
        not answer says nothing about this cable.
        """
        kind, ends = check
        if managed_fold and any(host not in managed_fold for host, _port in ends):
            return True
        if kind == "vlan-missing":
            # Its link is down, or the configuration gives it no VLAN any more.
            host, port = ends[0]
            return host in vlan_ports and port not in vlan_ports[host]
        if kind in ("maintenance-mode", *CONFIG_CHECKS, *not_as_configured.CHECKS):
            return False    # over when the switch says so, and a day after the last time that it was read
        if all(host in inventories for host, _port in ends):
            for host, port in ends:
                attrs = inventories[host].get(port)
                if attrs is None:
                    return True     # split, merged back or renamed
                if (len(ends) == 2 and isinstance(attrs, dict)
                        and str(attrs.get("oper")).upper() == "DOWN"):
                    return True     # no cable, or one that carries nothing
        if kind == "config-mtu-mismatch":
            host, port = ends[0]
            return host in config_ports and port not in config_ports[host]
        # Both ports are cabled to other peers now.
        return len(ends) == 2 and all(
            end in peers and peers[end] not in ends for end in ends)

    def analyze(self):
        self.unverified = self._previous_checks()
        try:
            with open(self.sidecar_path, encoding="utf-8") as handle:
                sidecar = json.load(handle)
                self.sidecar_age = self.now - int(os.fstat(handle.fileno()).st_mtime)
        except (OSError, ValueError):
            sidecar = None
        if not isinstance(sidecar, dict):
            return
        neighbors = sidecar.get("neighbors")
        ports_map = sidecar.get("ports")
        self.sidecar_created = sidecar.get("created")
        if not isinstance(neighbors, dict):
            neighbors = {}
        if not isinstance(ports_map, dict):
            # Pre-enrichment sidecar: neighbor identities exist, but no port
            # attributes were captured — checks cannot run until the next
            # LLDP collection with the PORT_MTU/PORT_SPEED sections.
            self.sidecar_state = "legacy"
            return
        report = os.path.join(os.path.dirname(self.sidecar_path), "lldp_results.ini")
        if not matches_lldp_scan(report, sidecar):
            self.sidecar_state = "mismatched"
            return
        self.sidecar_state = "ok"

        managed_fold = {name.casefold(): name for name in self.managed_devices}
        # Resolve legacy abbreviations against both inventories. An owner
        # removed since collection must keep its identity, even if its name
        # would now be a unique alias for another managed switch.
        owners = [*self.managed_devices, *ports_map]
        resolver = DeviceNameResolver(owners, managed=owners, allow_unlisted_fqdn=False)
        device_key = {resolver.key(name): name for name in ports_map
                      if name.casefold() in managed_fold}
        retired = {resolver.key(name) for name in ports_map
                   if name.casefold() not in managed_fold}

        for device, ports in ports_map.items():
            if not isinstance(ports, dict):
                continue
            if str(device).casefold() not in managed_fold:
                continue
            self.devices_covered.add(device)
            for port, attrs in ports.items():
                if not isinstance(attrs, dict):
                    continue
                self.ports_seen += 1
                mtu = attrs.get("mtu")
                if isinstance(mtu, int):
                    entry = self.mtu_distribution.setdefault(
                        mtu, {"ports": 0, "devices": set()})
                    entry["ports"] += 1
                    entry["devices"].add(device)

        # ------------------------------------------------------------------
        # Link-level checks (both ends managed, attributes from ports map)
        # ------------------------------------------------------------------
        current_neighbors = {name: ports for name, ports in neighbors.items()
                             if name in self.devices_covered}
        ambiguous = sidecar.get("ambiguous_neighbors")
        ambiguous = {dev: ports for dev, ports in ambiguous.items()
                     if dev in self.devices_covered and isinstance(ports, dict)
                     } if isinstance(ambiguous, dict) else {}
        # Two neighbors at the port of a server, such as its BMC, or a phone with a computer behind it,
        # leave out no link between two switches
        self.ports_ambiguous = sum(
            not isinstance(peers, list) or not peers or any(
                isinstance(peer, dict) and resolver.key(str(peer.get("device") or "")) in device_key for peer in peers)
            for ports in ambiguous.values() for peers in ports.values())
        claims, blocked = _neighbor_claims(current_neighbors, ambiguous, resolver)
        incomplete = sidecar.get("incomplete_neighbors")
        if isinstance(incomplete, dict):
            for device, ports in incomplete.items():
                if device in self.devices_covered and isinstance(ports, dict):
                    blocked.update((resolver.key(device), port) for port in ports)
        seen_links = set()
        for device, port_neighbors in sorted(current_neighbors.items(),
                                             key=lambda kv: str(kv[0]).casefold()):
            if not isinstance(port_neighbors, dict):
                continue
            local_ports = ports_map.get(device)
            local_ports = local_ports if isinstance(local_ports, dict) else {}
            for port, neighbor in sorted(port_neighbors.items()):
                if not isinstance(neighbor, dict):
                    continue
                remote_name = str(neighbor.get("device") or "")
                remote_port = str(neighbor.get("port") or "")
                if (not remote_name or not remote_port or is_eth0(port)
                        or is_eth0(remote_port)):
                    continue
                remote_key = resolver.key(remote_name)
                if remote_key in retired:
                    self.links_conflicting += 1
                    continue
                remote_device = device_key.get(remote_key)
                if remote_device is None:
                    continue    # unmanaged / uncollected neighbor: no attrs
                link_key = tuple(sorted((
                    (str(device).casefold(), port),
                    (remote_device.casefold(), remote_port),
                )))
                if link_key in seen_links:
                    continue
                seen_links.add(link_key)
                source = (resolver.key(device), port)
                target = (resolver.key(remote_device), remote_port)
                # An absent return observation can still be a one-way link.
                # A conflicting one must never manufacture a mismatch.
                if (source in blocked or target in blocked
                        or claims.get(target, source) != source):
                    self.links_conflicting += 1
                    continue
                local_attrs = local_ports.get(port)
                remote_ports = ports_map.get(remote_device)
                remote_attrs = remote_ports.get(remote_port) \
                    if isinstance(remote_ports, dict) else None
                local_attrs = local_attrs if isinstance(local_attrs, dict) else {}
                remote_attrs = remote_attrs if isinstance(remote_attrs, dict) else {}
                if any(str(attrs.get("oper")).upper() == "DOWN"
                       for attrs in (local_attrs, remote_attrs)):
                    self.links_conflicting += 1
                    continue
                self.links_checked += 1

                local_mtu = local_attrs.get("mtu")
                remote_mtu = remote_attrs.get("mtu")
                if isinstance(local_mtu, int) and isinstance(remote_mtu, int):
                    self.compared.add(("mtu-mismatch", link_key))
                    self.links_mtu_compared += 1
                    if local_mtu != remote_mtu:
                        self.findings.append({
                            "check": "mtu-mismatch", "severity": "critical",
                            "device_a": device, "port_a": port,
                            "value_a": str(local_mtu),
                            "device_b": remote_device, "port_b": remote_port,
                            "value_b": str(remote_mtu),
                            "detail": "running MTU differs between link ends",
                        })

                local_speed = local_attrs.get("speed")
                remote_speed = remote_attrs.get("speed")
                if isinstance(local_speed, int) and isinstance(remote_speed, int):
                    self.compared.add(("speed-mismatch", link_key))
                    self.links_speed_compared += 1
                    if local_speed != remote_speed:
                        self.findings.append({
                            "check": "speed-mismatch", "severity": "critical",
                            "device_a": device, "port_a": port,
                            "value_a": format_speed(local_speed),
                            "device_b": remote_device, "port_b": remote_port,
                            "value_b": format_speed(remote_speed),
                            "detail": "negotiated speed differs between link ends",
                        })

                # FEC/autoneg are best-effort attributes (ethtool on
                # carrier-up ports); the check only runs when both ends
                # reported a genuinely comparable value.  Drivers that answer
                # "Not-reported" (some host NICs) must not fabricate a
                # mismatch against a switch that reports its real encoding.
                local_fec = _comparable_fec(local_attrs.get("fec"))
                remote_fec = _comparable_fec(remote_attrs.get("fec"))
                if local_fec and remote_fec:
                    self.compared.add(("fec-mismatch", link_key))
                    self.links_fec_compared += 1
                    if local_fec != remote_fec:
                        self.findings.append({
                            "check": "fec-mismatch", "severity": "critical",
                            "device_a": device, "port_a": port,
                            "value_a": str(local_attrs.get("fec")),
                            "device_b": remote_device, "port_b": remote_port,
                            "value_b": str(remote_attrs.get("fec")),
                            "detail": "active FEC encoding differs between "
                                      "link ends",
                        })

                local_an = str(local_attrs.get("autoneg") or "").casefold()
                remote_an = str(remote_attrs.get("autoneg") or "").casefold()
                if local_an in ("on", "off") and remote_an in ("on", "off"):
                    self.compared.add(("autoneg-mismatch", link_key))
                    self.links_autoneg_compared += 1
                    if local_an != remote_an:
                        self.findings.append({
                            "check": "autoneg-mismatch", "severity": "warning",
                            "device_a": device, "port_a": port,
                            "value_a": local_an,
                            "device_b": remote_device, "port_b": remote_port,
                            "value_b": remote_an,
                            "detail": "auto-negotiation setting differs "
                                      "between link ends",
                        })

        # ------------------------------------------------------------------
        # Configured vs running MTU (per managed port with an explicit
        # `link mtu` line in the collected NVUE command export, or with one
        # in the file of the switch: that one is of this scan)
        # ------------------------------------------------------------------
        filed = sidecar.get("file_mtus")
        filed = filed if isinstance(filed, dict) else {}
        config_ports = {}
        dot1x_ports = {}
        collected = {}      # {device: (when, what its configuration says)}
        left_alone = {}
        config_devices = () if self.wiring_data_stale() else self.devices_covered
        for device in sorted(config_devices, key=str.casefold):
            config_path = os.path.join(self.configs_dir, "%s.txt" % device)
            try:
                with open(config_path, encoding="utf-8",
                          errors="replace") as handle:
                    text = handle.read()
                    configured = parse_configured_mtus(text)
                    if isinstance(filed.get(device), dict):
                        # For 9216 NVUE writes no line, and a port that lost its line is 9216 again. Not eth0, which is 1500 then
                        configured = {**{port: 9216 for port, mtu in configured.items() if mtu == 9216 or port != "eth0"}, **filed[device]}
                    written = os.fstat(handle.fileno()).st_mtime
            except OSError:
                continue
            # Only a readable NVUE export can establish the removal of an
            # explicit MTU rule. Empty, damaged or missing input is a gap.
            commands = [s.strip() for s in text.splitlines()
                        if s.strip() and not s.lstrip().startswith("#")]
            if (commands and all(s.startswith(("nv set ", "nv unset ")) and
                                 (not re.search(r"\blink\s+mtu\b", s) or _NV_MTU_RE.match(s))
                                 for s in commands)):
                config_ports[device.casefold()] = configured.keys()
            dot1x_ports[device] = {port for match in map(_NV_DOT1X_RE.match, commands) if match
                                   for port in expand_interface_spec(match[1])}
            left_alone[device] = {match[1] or "all" for match in map(_NV_LEFT_ALONE_RE.match, commands) if match}
            if self.configs_oldest is None or written < self.configs_oldest:
                self.configs_oldest = written
            # A snippet has lines of its own between the commands
            if any(s.startswith("nv set ") for s in commands):
                collected[device] = (int(written), same_everywhere.facts(text, expand_interface_spec))
            ports = ports_map.get(device)
            ports = ports if isinstance(ports, dict) else {}
            for port, attrs in sorted(ports.items()):
                if not isinstance(attrs, dict):
                    continue
                running = attrs.get("mtu")
                expected = configured.get(port)
                if not isinstance(running, int) or expected is None:
                    continue
                self.ports_config_compared += 1
                self.compared.add(("config-mtu-mismatch", ((device.casefold(), port),)))
                if running != expected:
                    self.findings.append({
                        "check": "config-mtu-mismatch", "severity": "warning",
                        "device_a": device, "port_a": port,
                        "value_a": str(running),
                        "device_b": None, "port_b": None,
                        "value_b": str(expected),
                        "detail": "running MTU differs from configured "
                                  "`link mtu`",
                    })

        vlan_ports = self._check_vlans(sidecar, config_devices, dot1x_ports)
        self._check_maintenance(sidecar, config_devices)
        self._check_own_state(sidecar, config_devices, left_alone)
        self._check_configurations(collected, current_neighbors)
        if not self.wiring_data_stale():
            self.unverified.difference_update(self.compared)
            peers = (_verified_peers(report, sidecar.get("scan_id"))
                     if self.unverified else {})
            # A device that printed link states listed all of its ports.
            inventories = {
                device.casefold(): ports_map[device]
                for device in self.devices_covered
                if any(isinstance(attrs, dict) and attrs.get("oper")
                       for attrs in ports_map[device].values())
            } if self.unverified else {}
            retired = {
                check for check in self.unverified
                if self._left_scope(check, managed_fold, inventories, config_ports, peers, vlan_ports)
                or self.now - self.unverified_since.setdefault(check, self.now)
                > UNVERIFIED_MAX_AGE_SEC
            }
            self.unverified.difference_update(retired)
            # A verified new incident needs its own recovery even if an
            # unrelated check left scope during this same collection.
            if self.findings and not self.unverified:
                self.scope_changed = False
            elif retired:
                self.scope_changed = True
        self.unverified_since = {check: since for check, since
                                 in self.unverified_since.items()
                                 if check in self.unverified}
        severity_rank = {"critical": 0, "warning": 1}
        self.findings.sort(key=lambda item: (
            severity_rank.get(item["severity"], 2), item["check"],
            str(item["device_a"]).casefold(), item["port_a"]))

    def _check_vlans(self, sidecar, devices, dot1x_ports):
        """Ports whose bridge lacks a VLAN of their configuration; returns {host: the ports compared}.

        The host behind such a port reaches nobody, and the link, the configuration and
        LLDP are all well. A switch that applies a configuration at the moment of the scan
        looks the same: it counts when the next scan sees it again. A scan in between that did
        not read the switch begins it anew.
        """
        seen_at = self.now - (self.sidecar_age or 0)
        reported = sidecar.get("bridge_vlans")
        reported = reported if isinstance(reported, dict) else {}
        compared, seen_before, self.vlans_seen = {}, self.vlans_seen, {}
        for device in sorted(devices, key=str.casefold):
            vlans, host = reported.get(device), device.casefold()
            if not isinstance(vlans, dict):
                continue
            compared[host] = set(vlans["checked"]) - dot1x_ports.get(device, set())
            for port in sorted(compared[host]):
                check = ("vlan-missing", ((host, port),))
                self.compared.add(check)
                self.ports_vlan_compared += 1
                lacks = vlans["missing"].get(port)
                if not lacks:
                    continue
                if check not in self.unverified:
                    since = seen_before.get(check, seen_at if self.vlans_compared_before else -seen_at)
                    if seen_at - abs(since) < SECOND_LOOK_SEC:
                        self.vlans_seen[check] = since
                        continue
                    self.open_since[check] = max(since, 0)
                self.vlans_lacking[" ".join(check[1][0])] = _few_vlans(lacks["missing"])
                several = not lacks["missing"].isdigit()
                self.findings.append({
                    "check": "vlan-missing", "severity": "critical",
                    "device_a": device, "port_a": port,
                    "value_a": _few_vlans(lacks["running"]) or "none",
                    "device_b": None, "port_b": None,
                    "value_b": _few_vlans(lacks["configured"]),
                    "detail": "VLAN%s %s of its configuration %s not on the port" % (
                        "s" if several else "", _few_vlans(lacks["missing"]), "are" if several else "is"),
                })
        return compared

    def _check_maintenance(self, sidecar, devices):
        """Switches in maintenance mode: no other page says why a spine carries nothing while all of its sessions are up.

        Somebody works there, or has forgotten to switch it off again. Two scans have to see it, as with a VLAN.
        """
        seen_at = self.now - (self.sidecar_age or 0)
        reported = sidecar.get("maintenance")
        reported = reported if isinstance(reported, dict) else {}
        seen_before, self.maintenance_seen = self.maintenance_seen, {}
        for device in sorted(devices, key=str.casefold):
            units, host = reported.get(device), device.casefold()
            if not isinstance(units, dict):
                continue
            self.maintenance_read += 1
            self.compared.update(check for check in self.unverified if check[0] == "maintenance-mode" and check[1][0][0] == host)
            for unit, since in sorted(units.items()):
                check = ("maintenance-mode", ((host, unit),))
                if check not in self.unverified:
                    first = seen_before.get(check, seen_at)
                    if seen_at - first < SECOND_LOOK_SEC:
                        self.maintenance_seen[check] = first
                        continue
                    self.open_since[check] = since
                self.findings.append({
                    "check": "maintenance-mode", "severity": "warning",
                    "device_a": device, "port_a": unit, "value_a": "enabled",
                    "device_b": None, "port_b": None, "value_b": None,
                    "detail": "in maintenance mode: " + MAINTENANCE.get(unit, ROUTED_AROUND),
                })

    def _check_own_state(self, sidecar, devices, left_alone):
        """What a switch does otherwise than its own configuration says. Two scans have to see it, as with a VLAN."""
        seen_at = self.now - (self.sidecar_age or 0)
        reported = sidecar.get("own_state")
        reported = reported if isinstance(reported, dict) else {}
        tables, lines_file = os.path.join(self.result_dir, "fabric-tables"), os.path.join(self.result_dir, "frr-lines-not-printed.json")
        elsewhere = not_as_configured.own_hosts(tables, devices, self.now)
        try:
            with open(lines_file, encoding="utf-8") as handle:
                lines = json.load(handle)
        except (OSError, ValueError):
            lines = {}
        seen_before, self.own_seen = self.own_seen, {}
        for device in sorted(devices, key=str.casefold):
            state, host = reported.get(device), device.casefold()
            state = dict(state) if isinstance(state, dict) else {}
            hosts = elsewhere.get(device)
            if not state and hosts is None:
                continue
            if "frr" in state and not state["frr"][1]:
                rows, more, file = state["frr"]
                rows, lines[device] = not_as_configured.typed_lines(rows, file, lines.get(device))
                state["frr"] = [rows, more]
            if state:
                self.own_read.add(device)
            made, found = not_as_configured.findings(device, state, left_alone.get(device, ()), hosts)
            self.compared.update(check for check in self.unverified if check[0] in made and check[1][0][0] == host)
            for finding in found:
                check = _finding_key(finding)
                if check not in self.unverified:
                    # What was there when the switch was looked at for the first time may be so for weeks
                    first = seen_before.get(check, seen_at if host in self.own_read_before else -seen_at)
                    if seen_at - abs(first) < SECOND_LOOK_SEC:
                        self.own_seen[check] = first
                        continue
                    self.open_since[check] = finding["since"] or max(first, 0)
                self.findings.append(finding)
        managed = set(self.managed_devices)
        _atomic_write(lines_file, json.dumps({device: known for device, known in lines.items() if device in managed}, separators=(",", ":")) + "\n")

    def _check_configurations(self, collected, neighbors):
        """What one leaf has otherwise than the others, or two switches have that one alone may have.

        The page has it at once. A message waits for the next collection: while a change goes
        from switch to switch, half of them differ from the other half.
        """
        newest = max((written for written, _known in collected.values()), default=0)
        current = {device: known for device, (written, known) in collected.items() if newest - written <= CONFIG_MAX_AGE_SEC}
        self.configs_compared = set(current)
        read = {device.casefold() for device in current}
        self.compared.update(check for check in self.unverified if check[0] in CONFIG_CHECKS and check[1][0][0] in read)
        names = {device.casefold(): device for device in current}
        ends = {(device, port): (names.get(str(peer.get("device")).casefold(), peer.get("device")), peer.get("port"))
                for device, ports in neighbors.items() for port, peer in ports.items() if isinstance(peer, dict)}
        try:
            with open(os.path.join(self.result_dir, "summary", "evpn-summary.json"), encoding="utf-8") as handle:
                evpn = json.load(handle)
            fabrics, peers, networks = evpn.get("fabrics") or {}, evpn.get("peers") or {}, evpn.get("networks")
        except (OSError, ValueError, AttributeError):
            fabrics, peers, networks = {}, {}, None
        looks_before, self.config_looks = self.config_looks, {}
        for finding in same_everywhere.findings(current, ends, fabrics, peers, networks):
            finding = {"severity": "critical", **finding}
            check, written = _finding_key(finding), collected[finding["device_a"]][0]
            self.config_looks[check] = [(looks_before.get(check) or [written])[0], written]
            self.findings.append(finding)
        # Of a switch whose configuration was not read this time nobody knows
        self.config_looks.update((check, looks) for check, looks in looks_before.items() if check[1][0][0] not in read)

    def _waits(self, check):
        """Whether a difference between configurations was seen in one collection only."""
        first, last = self.config_looks.get(check) or (0, 1)
        return check[0] in CONFIG_CHECKS and first == last

    # ------------------------------------------------------------------
    # Persistence + report
    # ------------------------------------------------------------------
    def wiring_data_stale(self):
        return (self.sidecar_state == "ok" and self.sidecar_age is not None
                and not -300 <= self.sidecar_age <= WIRING_DATA_MAX_AGE_SEC)

    def collection_status(self):
        if self.sidecar_state != "ok":
            return "unavailable"
        if not self.devices_covered:
            return "unavailable"
        if (self.unverified or self.links_conflicting or self.ports_ambiguous
                or self.wiring_data_stale()):
            # Old inputs are not a current view of every device.
            return "partial"
        missing = {name.casefold() for name in self.managed_devices} - \
            {str(name).casefold() for name in self.devices_covered}
        return "partial" if missing else "current"

    def summary_counts(self):
        by_check = {"mtu-mismatch": 0, "speed-mismatch": 0,
                    "config-mtu-mismatch": 0, "vlan-missing": 0,
                    "fec-mismatch": 0, "autoneg-mismatch": 0, "maintenance-mode": 0, **dict.fromkeys(not_as_configured.CHECKS, 0),
                    **dict.fromkeys(CONFIG_CHECKS, 0)}
        for finding in self.findings:
            by_check[finding["check"]] = by_check.get(finding["check"], 0) + 1
        return {
            "devices_expected": len(self.managed_devices),
            "devices_covered": len(self.devices_covered),
            "links_checked": self.links_checked,
            "links_conflicting": self.links_conflicting,
            "ports_ambiguous": self.ports_ambiguous,
            "links_mtu_compared": self.links_mtu_compared,
            "links_speed_compared": self.links_speed_compared,
            "links_fec_compared": self.links_fec_compared,
            "links_autoneg_compared": self.links_autoneg_compared,
            "ports_seen": self.ports_seen,
            "ports_config_compared": self.ports_config_compared,
            "ports_vlan_compared": self.ports_vlan_compared,
            "mtu_mismatches": by_check["mtu-mismatch"],
            "speed_mismatches": by_check["speed-mismatch"],
            "config_mtu_mismatches": by_check["config-mtu-mismatch"],
            "fec_mismatches": by_check["fec-mismatch"],
            "autoneg_mismatches": by_check["autoneg-mismatch"],
            "vlans_missing": by_check["vlan-missing"],
            "maintenance_read": self.maintenance_read,
            "maintenance_modes": by_check["maintenance-mode"],
            "switches_compared": len(self.own_read),
            "not_as_configured": sum(by_check[check] for check in not_as_configured.CHECKS),
            "not_as_configured_critical": sum(row["severity"] == "critical" for row in self.findings if row["check"] in not_as_configured.CHECKS),
            "configs_compared": len(self.configs_compared),
            "configs_disagree": sum(by_check[check] for check in CONFIG_CHECKS),
            "findings_total": len(self.findings),
        }

    def export_rows(self):
        rows = []
        for finding in self.findings:
            rows.append({
                "check": finding["check"],
                "severity": finding["severity"],
                "device_a": finding["device_a"],
                "port_a": finding["port_a"],
                "value_a": finding["value_a"],
                "device_b": finding["device_b"],
                "port_b": finding["port_b"],
                "value_b": finding["value_b"],
                "detail": finding["detail"],
            })
        return rows

    # ------------------------------------------------------------------
    # HTML
    # ------------------------------------------------------------------
    def export_html(self, output_file):
        status = self.collection_status()
        counts = self.summary_counts()

        machine_summary = (
            '<div data-analysis-summary="fabric-check"'
            ' data-collection-status="%s"'
            ' data-devices-expected="%d"'
            ' data-devices-covered="%d"'
            ' data-links-checked="%d"'
            ' data-mtu-mismatches="%d"'
            ' data-speed-mismatches="%d"'
            ' data-config-mtu-mismatches="%d"'
            ' data-fec-mismatches="%d"'
            ' data-autoneg-mismatches="%d"'
            ' data-vlans-missing="%d"'
            ' data-maintenance-modes="%d"'
            ' data-configs-disagree="%d"'
            ' data-not-as-configured="%d"'
            ' data-findings-total="%d" style="display:none"></div>'
        ) % (
            status, counts["devices_expected"], counts["devices_covered"],
            counts["links_checked"], counts["mtu_mismatches"],
            counts["speed_mismatches"], counts["config_mtu_mismatches"],
            counts["fec_mismatches"], counts["autoneg_mismatches"],
            counts["vlans_missing"], counts["maintenance_modes"], counts["configs_disagree"],
            counts["not_as_configured"], counts["findings_total"],
        )

        # "created" is the LLDP run's local wall clock, written 21-10-03.
        wiring_text = html.escape(str(self.sidecar_created or "N/A"))
        try:
            wiring_text = local_time(time.mktime(
                time.strptime(wiring_text, "%Y-%m-%d %H-%M-%S")))
        except (ValueError, OverflowError):
            pass
        inputs_text = "wiring data: %s" % wiring_text
        if self.configs_oldest is not None:
            inputs_text += " &middot; configs: %s" % local_time(self.configs_oldest)

        stale_banner = ""
        if self.wiring_data_stale() and self.sidecar_age < 0:
            stale_banner = ("<div class='coverage-banner'>The wiring data has a future "
                            "timestamp. Check the collector clock and run analysis again.</div>")
        elif self.wiring_data_stale():
            stale_banner = (
                "<div class='coverage-banner'>"
                "The wiring data this page compares was collected at <b>%s</b> "
                "(%d hours ago) and the LLDP stage has not published since. "
                "The findings describe that moment, not the fabric now; "
                "Run Analysis collects the wiring data again.</div>"
            ) % (wiring_text, self.sidecar_age // 3600)

        coverage_banner = ""
        if status == "unavailable":
            if self.sidecar_state == "mismatched":
                coverage_banner = (
                    "<div class='coverage-banner banner-critical'>"
                    "The LLDP port data does not match the latest Wiring report. "
                    "Run a fresh collection to compare link settings.</div>"
                )
            elif self.sidecar_state == "legacy":
                coverage_banner = (
                    "<div class='coverage-banner banner-critical'>"
                    "The LLDP neighbor sidecar predates port-attribute "
                    "collection &mdash; link checks need one fresh LLDP "
                    "collection cycle (runs automatically with the pipeline)."
                    "</div>"
                )
            else:
                coverage_banner = (
                    "<div class='coverage-banner banner-critical'>"
                    "No LLDP neighbor data available &mdash; link consistency "
                    "cannot be evaluated. Empty tables below do <b>not</b> "
                    "mean the fabric is consistent.</div>"
                )
        elif status == "partial":
            missing = sorted(
                name for name in self.managed_devices
                if str(name).casefold() not in
                {str(item).casefold() for item in self.devices_covered})
            shown = ", ".join(missing[:6])
            if len(missing) > 6:
                shown += " (+%d more)" % (len(missing) - 6)
            if missing:
                coverage_banner = (
                    "<div class='coverage-banner'>"
                    "Partial coverage &mdash; %d/%d managed devices in the LLDP "
                    "collection; links touching missing devices are not checked. "
                    "<span class='banner-detail'>[%s]</span></div>"
                ) % (counts["devices_covered"], counts["devices_expected"],
                     html.escape(shown))
        if self.links_conflicting or self.ports_ambiguous:
            coverage_banner += (
                "<div class='coverage-banner'>Excluded from link checks: %d "
                "conflicting links and %d ports with ambiguous LLDP neighbors. "
                "Review Wiring.</div>"
            ) % (self.links_conflicting, self.ports_ambiguous)
        if self.unverified:
            details = [
                kind + " " + " ↔ ".join(f"{host}:{port}" for host, port in ends)
                for kind, ends in sorted(self.unverified)[:6]
            ]
            coverage_banner += (
                "<div class='coverage-banner'>%d previous mismatch(es) could not be "
                "rechecked. Recovery is unconfirmed. %s</div>"
            ) % (len(self.unverified), html.escape(", ".join(details)))
        coverage_banner = stale_banner + coverage_banner

        def check_card(bad_class, mismatches, compared, label, action, *counted):
            # A check that compared nothing has no result; zero is not "clean".
            if not compared:
                return ("card-info", "N/A", label, action)
            return (bad_class if mismatches else "card-excellent",
                    mismatches, label, action, *counted)

        cards = [
            ("card-info", counts["links_checked"], "LINKS CHECKED", "",
             "cables between two switches"),
            check_card("card-critical", counts["mtu_mismatches"],
                       counts["links_mtu_compared"], "MTU MISMATCHES", "mtu"),
            check_card("card-critical", counts["speed_mismatches"],
                       counts["links_speed_compared"], "SPEED MISMATCHES", "speed"),
            check_card("card-critical", counts["fec_mismatches"],
                       counts["links_fec_compared"], "FEC MISMATCHES", "fec"),
            check_card("card-warning", counts["autoneg_mismatches"],
                       counts["links_autoneg_compared"], "AUTONEG MISMATCHES",
                       "autoneg"),
            check_card("card-warning", counts["config_mtu_mismatches"],
                       counts["ports_config_compared"],
                       "CONFIG &ne; RUNNING MTU", "config"),
            check_card("card-critical", counts["vlans_missing"],
                       counts["ports_vlan_compared"],
                       "PORTS WITHOUT THEIR VLAN", "vlan",
                       "of %s bridge ports that are up" % "{:,}".format(counts["ports_vlan_compared"])),
            ("card-info", "%d/%d" % (counts["devices_covered"],
                                     counts["devices_expected"]),
             "DEVICES COVERED", ""),
        ]
        cards.insert(-1, check_card("card-critical", counts["configs_disagree"], counts["configs_compared"], "CONFIGURATIONS DISAGREE", "configs"))
        cards.insert(-1, check_card("card-critical" if counts["not_as_configured_critical"] else "card-warning", counts["not_as_configured"],
                                    counts["switches_compared"], "NOT AS CONFIGURED", "own", "of %d switches" % counts["switches_compared"]))
        if counts["maintenance_read"]:      # an older Cumulus has no such mode
            cards.insert(-1, check_card("card-warning", counts["maintenance_modes"], True, "IN MAINTENANCE MODE", "maintenance"))
        cards_html = "".join(
            "<div class='summary-card %s%s'%s><div class='metric'>%s</div>"
            "<div class='metric-label'>%s</div>%s</div>" % (
                cls, ("" if action else " noclick"),
                (" onclick=\"cardFilter('%s', this)\"" % action) if action else "",
                "{:,}".format(value) if isinstance(value, int) else value, label,
                "<div class='metric-sub'>%s</div>" % counted[0] if counted else "")
            for cls, value, label, action, *counted in cards)

        finding_html = []
        for finding in self.findings:
            severity = finding["severity"]
            badge = ("<span class='badge badge-red'>critical</span>"
                     if severity == "critical" else
                     "<span class='badge badge-orange'>warning</span>")
            check_label = {
                "mtu-mismatch": "MTU mismatch",
                "speed-mismatch": "Speed mismatch",
                "fec-mismatch": "FEC mismatch",
                "autoneg-mismatch": "Autoneg mismatch",
                "config-mtu-mismatch": "Config &ne; running MTU",
                "vlan-missing": "VLAN missing on the port",
                "maintenance-mode": "In maintenance mode",
                "not-the-same": "Not the same everywhere",
                "used-twice": "Used twice",
                **{check: words[0] for check, words in not_as_configured.CHECKS.items()},
            }.get(finding["check"], html.escape(finding["check"]))
            devices_attr = " ".join(
                sorted({str(finding["device_a"]).lower()} |
                       ({str(finding["device_b"]).lower()}
                        if finding["device_b"] else set())))
            side_b = ("<td>%s</td><td class='mono'>%s</td>" % (
                html.escape(str(finding["device_b"])),
                html.escape(str(finding["port_b"]))
            )) if finding["device_b"] else \
                "<td><span class='dim'>&mdash;</span></td>" \
                "<td><span class='dim'>&mdash;</span></td>"
            finding_html.append(
                "<tr data-devices='%s' data-check='%s' data-severity='%s'>"
                "<td data-sort='%d' data-filter='%s'>%s</td><td>%s</td>"
                "<td>%s</td><td class='mono'>%s</td>"
                "<td class='mono'>%s</td>%s<td class='mono'>%s</td>"
                "<td>%s</td></tr>" % (
                    html.escape(devices_attr, quote=True),
                    finding["check"], severity,
                    0 if severity == "critical" else 1, severity, badge,
                    check_label,
                    html.escape(str(finding["device_a"])),
                    html.escape(str(finding["port_a"])),
                    html.escape(str(finding["value_a"])),
                    side_b,
                    "&mdash;" if finding["value_b"] is None else html.escape(str(finding["value_b"])),
                    html.escape(finding["detail"]) + (
                        ", since %s" % local_time(self.open_since[_finding_key(finding)])
                        if finding["check"] in ("vlan-missing", "maintenance-mode", *not_as_configured.CHECKS) and self.open_since.get(_finding_key(finding)) else ""),
                ))
        if not finding_html:
            if status == "current" and not self.links_checked:
                finding_html.append(
                    "<tr><td colspan='9' class='empty'><span class='dim'>No "
                    "cable between two switches: there is nothing to compare."
                    "</span></td></tr>")
            elif status == "current":
                finding_html.append(
                    "<tr><td colspan='9' class='empty'>No link consistency "
                    "issues found &mdash; MTU and speed agree on every "
                    "checked link.</td></tr>")
            else:
                finding_html.append(
                    "<tr><td colspan='9' class='empty empty-stale'>No "
                    "findings &mdash; but coverage is incomplete (see banner)."
                    "</td></tr>")

        mtu_html = []
        total_mtu_ports = sum(entry["ports"] for entry in
                              self.mtu_distribution.values())
        for mtu_value in sorted(self.mtu_distribution,
                                key=lambda value:
                                -self.mtu_distribution[value]["ports"]):
            entry = self.mtu_distribution[mtu_value]
            share = (100.0 * entry["ports"] / total_mtu_ports) \
                if total_mtu_ports else 0.0
            mtu_html.append(
                "<tr><td data-sort='%d' class='mono'>%d</td>"
                "<td data-sort='%d'>%s</td><td data-sort='%d'>%d</td>"
                "<td data-sort='%.1f'>%.1f%%</td></tr>" % (
                    mtu_value, mtu_value,
                    entry["ports"], "{:,}".format(entry["ports"]),
                    len(entry["devices"]), len(entry["devices"]),
                    share, share,
                ))
        if not mtu_html:
            mtu_html.append(
                "<tr><td colspan='4' class='empty empty-stale'>No port MTU "
                "data collected yet.</td></tr>")

        html_doc = _PAGE_TEMPLATE
        html_doc = html_doc.replace("__MACHINE_SUMMARY__", machine_summary)
        html_doc = html_doc.replace("__OWN_CHECKS__", " ".join(not_as_configured.CHECKS))
        html_doc = html_doc.replace("__COVERAGE_BANNER__", coverage_banner)
        html_doc = html_doc.replace("__NOW__", local_time(self.now))
        html_doc = html_doc.replace("__INPUTS__", inputs_text)
        html_doc = html_doc.replace("__CARDS__", cards_html)
        html_doc = html_doc.replace("__FINDING_ROWS__", "\n".join(finding_html))
        html_doc = html_doc.replace("__MTU_ROWS__", "\n".join(mtu_html))
        html_doc = html_doc.replace("__SIDECAR_CREATED__", wiring_text)
        html_doc = html_doc.replace(
            "__DEVICES__",
            json.dumps(sorted(self.devices_covered, key=str.casefold)))
        _atomic_write(output_file, html_doc)

        summary_path = os.path.join(
            os.path.dirname(os.path.abspath(output_file)),
            "summary", "fabric-check-summary.json",
        )
        generated_at = int(time.time())
        summary_counts = self.summary_counts()
        open_checks = sorted(self.unverified if self.wiring_data_stale() else
                             self.unverified | {_finding_key(row) for row in self.findings})
        waiting_checks = [check for check in open_checks if self._waits(check)]
        open_checks = [check for check in open_checks if not self._waits(check)]
        _atomic_write(summary_path, json.dumps({
            "domain": "fabric-check",
            "generated_at": generated_at,
            "collection_status": status,
            "wiring_sample_at": self.now - self.sidecar_age if self.sidecar_age is not None else None,
            "wiring_current": self.sidecar_state == "ok" and not self.wiring_data_stale(),
            "open_checks": open_checks,
            # On the page, and for the messages not before the next collection has it too
            "waiting_checks": waiting_checks,
            "config_looks": sorted([kind, *ends[0], *looks] for (kind, ends), looks in self.config_looks.items()),
            "config_faults": sum(_finding_key(row) in open_checks for row in self.findings if row["check"] in CONFIG_CHECKS),
            "configs_read": sorted(self.configs_compared),
            # For the Timeline: the export has no name for them
            "disagreements": [[row["device_a"], row["name"], row["detail"]] for row in self.findings if row["check"] in CONFIG_CHECKS][:500],
            "open_since": [[*check, self.open_since.get(check, self.now)] for check in open_checks],
            "unverified_checks": len(self.unverified),
            "unverified_since": sorted(
                [kind, ends, since] for (kind, ends), since
                in self.unverified_since.items()),
            "vlans_seen": sorted([*ends[0], since] for (_kind, ends), since in self.vlans_seen.items()),
            "vlans_lacking": self.vlans_lacking,
            "maintenance_seen": sorted([*ends[0], since] for (_kind, ends), since in self.maintenance_seen.items()),
            "own_read": sorted(self.own_read),
            "own_seen": sorted([kind, *ends[0], since] for (kind, ends), since in self.own_seen.items()),
            # What the export has no words for, the worst first; with those of a switch that was not read this time
            "own_faults": ([[row["check"], row["device_a"], row["name"], row["severity"], row["text"]] for row in self.findings if row["check"] in not_as_configured.CHECKS]
                           + [row for row in self.own_faults_before if (row[0], ((row[1].casefold(), row[2]),)) in self.unverified])[:500],
            "checks_retired": self.scope_changed,
            **summary_counts,
        }) + "\n")

        export_artifacts.write_export(
            os.path.dirname(os.path.abspath(output_file)),
            "fabric-check", self.export_rows(), summary_counts, status,
            generated_at=generated_at,
        )


_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
    <script src="/css/theme.js"></script>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Fabric Check Analysis</title>
<link rel="shortcut icon" href="/png/favicon.ico">
<link rel="stylesheet" type="text/css" href="/css/select2.min.css">
<link rel="stylesheet" type="text/css" href="/css/table-filter.css?v=20270101-tf-5">
<style>
* { margin:0; padding:0; box-sizing:border-box; }
body { font-family:'Segoe UI',Tahoma,Geneva,Verdana,sans-serif; background:#1e1e1e; color:#d4d4d4; padding:20px; min-height:100vh; }
.page-header { display:flex; justify-content:space-between; align-items:center; margin-bottom:20px; padding-bottom:15px; border-bottom:1px solid #404040; }
.page-title { font-size:24px; font-weight:600; color:#76b900; }
.header-right { display:flex; align-items:center; gap:14px; }
.last-updated { font-size:13px; color:#888; }
.btn { background:#333; color:#d4d4d4; border:1px solid #404040; padding:8px 14px; border-radius:6px; cursor:pointer; font-size:13px; }
.btn:hover { background:#3c3c3c; border-color:#76b900; }
.dashboard-section { background:#2d2d2d; border-radius:8px; margin-bottom:20px; overflow:hidden; }
.section-header { padding:12px 16px; background:#333; font-weight:600; font-size:14px; color:#76b900; border-bottom:1px solid #404040; }
.section-content { padding:16px; overflow-x:auto; }
.summary-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; }
.summary-card { background:#252526; padding:15px; border-radius:6px; border-left:3px solid #76b900; }
.card-excellent { border-left-color:#76b900; }
.card-info { border-left-color:#4fc3f7; }
.card-warning { border-left-color:#ff9800; }
.card-critical { border-left-color:#f44336; }
.metric { font-size:22px; font-weight:bold; color:#d4d4d4; }
.metric-label { font-size:12px; color:#888; margin-top:4px; }
.metric-sub { font-size:10px; color:#999; margin-top:2px; }
table.fc-table { width:100%; border-collapse:collapse; font-size:13px; }
.fc-table th, .fc-table td { border:1px solid #404040; padding:9px 11px; text-align:left; vertical-align:top; }
.fc-table th { background:#333; color:#76b900; font-weight:600; font-size:12px; cursor:pointer; user-select:none; }
.fc-table th:hover { background:#3c3c3c; }
.fc-table tbody tr { background:#252526; }
.fc-table tbody tr:hover { background:#2d2d2d; }
.mono { font-family:'Consolas','Courier New',monospace; font-size:12px; }
.dim { color:#888; font-size:11px; }
.empty { text-align:center; color:#76b900; padding:18px; }
.empty.empty-stale { color:#ffb74d; }
.coverage-banner { margin:0 0 16px; padding:9px 12px; background:#35270f; color:#ffb74d; border:1px solid #6d511d; border-radius:6px; font-size:13px; }
.coverage-banner.banner-critical { background:#3a1e1e; color:#ff6b6b; border-color:#6d2020; }
.coverage-banner b { color:inherit; }
.coverage-banner .banner-detail { color:#c8964a; font-size:11px; }
.badge { display:inline-block; padding:3px 9px; border-radius:4px; font-size:11px; font-weight:600; text-transform:uppercase; }
.badge-green { background:rgba(118,185,0,0.2); color:#76b900; }
.badge-red { background:rgba(244,67,54,0.2); color:#ff6b6b; }
.badge-orange { background:rgba(255,152,0,0.2); color:#ffb74d; }
.badge-gray { background:rgba(158,158,158,0.2); color:#999; }
.modal { display:none; position:fixed; z-index:2000; left:0; top:0; width:100%; height:100%; background:rgba(0,0,0,0.7); }
.modal.show { display:flex; justify-content:center; align-items:center; }
.modal-box { background:#2d2d2d; border-radius:8px; width:90%; max-width:680px; max-height:82vh; overflow:auto; box-shadow:0 4px 20px rgba(0,0,0,0.5); }
.modal-head { display:flex; justify-content:space-between; align-items:center; padding:14px 18px; background:#333; border-bottom:1px solid #444; }
.modal-head h3 { color:#76b900; font-size:16px; margin:0; }
.modal-close { background:none; border:none; color:#888; font-size:24px; cursor:pointer; }
.modal-body { padding:18px; font-size:13px; line-height:1.6; }
.modal-body h4 { color:#76b900; margin:12px 0 4px; font-size:13px; }
.modal-body code { background:#1e1e1e; padding:1px 5px; border-radius:3px; color:#e0c64a; }
.action-buttons { display:flex; gap:10px; align-items:center; flex-wrap:wrap; }
.btn { padding:8px 14px; border:none; border-radius:4px; font-size:13px; font-weight:500; cursor:pointer; display:flex; align-items:center; gap:6px; }
.btn-primary { background:linear-gradient(0deg,#76b900 0%,#5a8c00 100%); color:#fff; }
.btn-primary:hover { background:linear-gradient(0deg,#8bd400 0%,#6ba000 100%); }
.btn-secondary { background:linear-gradient(0deg,#4fc3f7 0%,#0288d1 100%); color:#fff; }
.btn-secondary:hover { background:linear-gradient(0deg,#81d4fa 0%,#039be5 100%); }
.device-search-container { display:flex; align-items:center; gap:8px; }
.device-search-container .select2-container { min-width:180px; }
.device-search-container .select2-container--default .select2-selection--single { height:34px; border:1px solid #555; border-radius:4px; background:#3c3c3c; display:flex; align-items:center; }
.device-search-container .select2-container--default .select2-selection--single .select2-selection__rendered { line-height:34px; color:#d4d4d4; padding-left:10px; font-size:13px; }
.device-search-container .select2-container--default .select2-selection--single .select2-selection__arrow { height:34px; }
.select2-dropdown { background:#2d2d2d; border:1px solid #555; }
.select2-container--default .select2-results__option { color:#d4d4d4; padding:8px 12px; }
.select2-container--default .select2-results__option--highlighted[aria-selected] { background:#76b900; color:#000; }
.select2-container--default .select2-search--dropdown .select2-search__field { background:#3c3c3c; border:1px solid #555; color:#d4d4d4; }
.clear-search-btn { background:#f44336; color:#fff; border:none; padding:6px 10px; border-radius:4px; cursor:pointer; font-size:12px; display:none; }
.summary-card { cursor:pointer; transition:all 0.15s; }
.summary-card:hover { background:#2d2d2d; transform:translateY(-1px); }
.summary-card.active { background:#333; border-left-width:6px; }
.summary-card.noclick { cursor:default; }
.summary-card.noclick:hover { background:#252526; transform:none; }
.filter-info { display:none; text-align:center; padding:9px 14px; margin-bottom:16px; background:rgba(118,185,0,0.1); border:1px solid rgba(118,185,0,0.3); border-radius:6px; color:#76b900; font-size:13px; }
.filter-info button { margin-left:10px; padding:4px 10px; background:#76b900; color:#000; border:none; border-radius:4px; cursor:pointer; }
@keyframes spin { from { transform:rotate(0deg); } to { transform:rotate(360deg); } }
</style>
</head>
<body>
__MACHINE_SUMMARY__
<div class="page-header">
  <div>
    <div class="page-title">Fabric Check Analysis</div>
    <div class="last-updated">Last Updated: __NOW__ &middot; __INPUTS__</div>
  </div>
  <div class="action-buttons">
    <div class="device-search-container">
      <select id="deviceSearch" style="width:200px;"><option value="">Search Device...</option></select>
      <button id="clearSearchBtn" class="clear-search-btn" onclick="clearDeviceSearch()">&#10005;</button>
    </div>
    <button class="btn btn-secondary" onclick="document.getElementById('thr').classList.add('show')" title="Sources &amp; semantics">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M3,17V19H9V17H3M3,5V7H13V5H3M13,21V19H21V17H13V15H11V21H13M7,9V11H3V13H7V15H9V9H7M21,13V11H11V13H21M15,9H17V7H21V5H17V3H15V9Z"/></svg>
      About</button>
    <button id="run-analysis" class="btn btn-secondary" onclick="runAnalysis()">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4Z"/></svg>
      Run Analysis</button>
    <button class="btn btn-primary" onclick="downloadCSV()">
      <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M14,2H6A2,2 0 0,0 4,4V20A2,2 0 0,0 6,22H18A2,2 0 0,0 20,20V8L14,2M18,20H6V4H13V9H18V20Z"/></svg>
      Download CSV</button>
  </div>
</div>
__COVERAGE_BANNER__
<div class="filter-info" id="filterInfo">Filtered &mdash; <span id="filterLabel"></span> <button onclick="showAllRows()">Show All</button></div>
<div class="dashboard-section">
  <div class="section-header">Summary</div>
  <div class="section-content"><div class="summary-grid">__CARDS__</div></div>
</div>
<div class="dashboard-section">
  <div class="section-header">Findings (link &amp; port consistency)</div>
  <div class="section-content">
    <table class="fc-table" id="fct" data-filterable>
      <thead><tr><th>Severity</th><th>Check</th><th>Device A</th><th>Port A</th><th>Value A</th><th>Device B</th><th>Port B</th><th>Value B</th><th>Detail</th></tr></thead>
      <tbody>__FINDING_ROWS__</tbody>
    </table>
  </div>
</div>
<div class="dashboard-section">
  <div class="section-header">Fabric MTU Distribution (collected physical ports)</div>
  <div class="section-content">
    <table class="fc-table" id="mtut" data-filterable>
      <thead><tr><th>MTU</th><th>Ports</th><th>Devices</th><th>Share</th></tr></thead>
      <tbody>__MTU_ROWS__</tbody>
    </table>
  </div>
</div>

<div class="modal" id="thr">
  <div class="modal-box">
    <div class="modal-head"><h3>Fabric Check &mdash; Sources &amp; Semantics</h3>
      <button class="modal-close" onclick="document.getElementById('thr').classList.remove('show')">&times;</button></div>
    <div class="modal-body">
      <h4>Data sources</h4>
      Per-port <b>running MTU</b> and <b>negotiated speed</b> are read from sysfs during the LLDP
      collection stage and published in the LLDP neighbor sidecar (created: <code>__SIDECAR_CREATED__</code>).
      Link pairing comes from observed LLDP neighborships; both ends must be managed devices for a link
      to be checked. <b>Configured MTU</b> comes from the collected
      <code>nv config show -o commands</code> exports (<code>nv set interface &lt;port&gt; link mtu</code>,
      compacted ranges expanded).
      <h4>Checks</h4>
      <b>MTU mismatch</b> (critical) &mdash; the two ends of a link run different MTUs; large frames are
      silently dropped in one direction. <b>Speed mismatch</b> (critical) &mdash; the two ends negotiated
      different speeds; usually a breakout or autoneg problem (down/absent ports report no speed and are
      not compared). <b>Config &ne; running MTU</b> (warning) &mdash; a port's running MTU differs from its
      explicit configured value; only ports with an explicit <code>link mtu</code> line are compared,
      platform defaults are never inferred. <b>VLAN missing on the port</b> (critical) &mdash; the bridge
      does not have a VLAN on a port that the configuration of the switch gives it: the link is up, and the
      host behind it reaches nobody. Both sides are read on the switch in the same second
      (<code>/etc/network/interfaces</code> and <code>bridge vlan show</code>), for ports whose link is up and
      that have no 802.1X; it counts when two scans in a row see it. <b>In maintenance mode</b> (warning)
      &mdash; somebody put the switch into the maintenance mode of NVUE
      (<code>nv set maintenance unit &lt;unit&gt; mode enabled</code>, Cumulus 5.13 and later): the other switches
      route around it, or its ports are shut, until it is switched off again. Read from
      <code>/etc/cumulus/maintenance.conf</code>; it counts when two scans in a row see it.
      <b>Not as configured</b> &mdash; the switch does something else than its own configuration says, because
      somebody typed a command on it or a change was applied by half: an address that is missing on an interface
      which is up (critical), a route or a firewall rule typed by hand (critical when it drops packets), a kernel
      setting (critical when the switch routes nothing any more), a line that FRR runs and its file does not have
      or the other way round, a file that was changed after NVUE wrote it, a configuration that was applied and not
      saved, a host at a port of the switch that it routes to another one, an interface that somebody has shut by
      hand (critical), a virtual gateway with another MAC address (critical), another MLAG priority, a VXLAN interface
      without its ARP suppression, and a switch that calls itself by another name. Every switch compares itself with its
      own files at each scan; lines with a password, a secret or a key do not leave it. Two scans in a row have to see
      it. A file that NVUE was told to <code>ignore</code> is left out, and all of them with <code>overwrite controlled</code>
      (<code>nv set system config apply</code>).
      <b>Not the same everywhere</b> (critical) &mdash; the gateway address of a VNI, the MAC of the gateway, its
      subnet or its VRF, or the L3VNI of a VRF, is another one on some switches: a server behind them
      reaches nobody, and works behind all others. <b>Used twice</b> (critical) &mdash; a router ID, a VTEP address
      or a link net (/30, /31, /126, /127) that one switch or one link alone may have. Both compare the collected configurations
      of the switches in <code>devices.yaml</code> that BGP sessions connect, so a mistake is seen with the next
      collection. Two sites or two pods, which have spines of their own, may have gateways and L3VNIs of their own; the
      shared VTEP address of an MLAG pair and an anycast loopback are no fault either.
      <h4>MTU distribution</h4>
      Informational view of the running MTU across every collected physical port &mdash; a healthy fabric is
      strongly clustered; small islands are worth explaining (host-facing vs fabric MTU is expected,
      a lone 1500 on a fabric link is not).
      <h4>Coverage</h4>
      Speed is reported only for ports with an active link; MTU is reported for down ports too. A device
      missing from the LLDP collection removes all of its links from the checked set &mdash; the coverage
      banner and the DEVICES COVERED card make that visible.
    </div>
  </div>
</div>

<script src="/css/jquery-3.5.1.min.js"></script>
<script src="/css/select2.min.js"></script>
<script>
var FC_DEVICES = __DEVICES__;
function sortKey(cell){ if(!cell) return ''; var v=cell.getAttribute('data-sort'); return v!==null ? v : (cell.innerText||'').trim(); }
function sortTable(tid, col, numeric) {
  var t = document.getElementById(tid), tb = t.tBodies[0];
  var rows = Array.prototype.slice.call(tb.rows).filter(function(r){return !r.querySelector('.empty');});
  if (!rows.length) return;
  var asc = t.getAttribute('data-sc') != (col+(numeric?'n':''));
  t.setAttribute('data-sc', asc ? (col+(numeric?'n':'')) : '');
  rows.sort(function(a,b){
    var x=sortKey(a.cells[col]), y=sortKey(b.cells[col]);
    if (numeric){ x=parseFloat(String(x).replace(/[^0-9.\\-]/g,''))||0; y=parseFloat(String(y).replace(/[^0-9.\\-]/g,''))||0; return asc?x-y:y-x; }
    return asc ? String(x).localeCompare(String(y)) : String(y).localeCompare(String(x));
  });
  rows.forEach(function(r){ tb.appendChild(r); });
}
['fct','mtut'].forEach(function(tid){
  var t=document.getElementById(tid); if(!t) return;
  Array.prototype.forEach.call(t.tHead.rows[0].cells, function(th, i){
    var num = /Severity|MTU|Ports|Devices|Share/i.test(th.innerText);
    th.addEventListener('click', function(){ sortTable(tid, i, num); });
  });
});
document.getElementById('thr').addEventListener('click', function(e){ if(e.target===this) this.classList.remove('show'); });

function allRows(){ return [].concat(
  Array.prototype.slice.call(document.querySelectorAll('#fct tbody tr')),
  Array.prototype.slice.call(document.querySelectorAll('#mtut tbody tr'))); }
function setFilterInfo(label){ var fi=document.getElementById('filterInfo'); if(fi){ document.getElementById('filterLabel').textContent=label; fi.style.display='block'; } }
function showAllRows(){
  allRows().forEach(function(r){ r.style.display=''; });
  document.querySelectorAll('.summary-card').forEach(function(c){ c.classList.remove('active'); });
  var fi=document.getElementById('filterInfo'); if(fi) fi.style.display='none';
  var cs=document.getElementById('clearSearchBtn'); if(cs) cs.style.display='none';
  if(window.jQuery && jQuery('#deviceSearch').data('select2')) jQuery('#deviceSearch').val('').trigger('change.select2');
}
function cardFilter(kind, card){
  showAllRows();        // and no device in the search box: the rows are those of all devices
  if(card) card.classList.add('active');
  var checkMap={mtu:'mtu-mismatch', speed:'speed-mismatch', fec:'fec-mismatch', autoneg:'autoneg-mismatch', config:'config-mtu-mismatch', vlan:'vlan-missing', maintenance:'maintenance-mode', configs:'not-the-same used-twice', own:'__OWN_CHECKS__'};
  var target=checkMap[kind];
  if(!target){ return; }
  Array.prototype.slice.call(document.querySelectorAll('#fct tbody tr')).forEach(function(r){
    if(r.querySelector('.empty')) return;
    r.style.display = target.split(' ').indexOf(r.getAttribute('data-check'))>-1 ? '' : 'none';
  });
  document.getElementById('fct').scrollIntoView({behavior:'smooth', block:'start'});
  var labels={mtu:'MTU mismatches', speed:'Speed mismatches', config:'Config \\u2260 running MTU', fec:'FEC mismatches', autoneg:'Autoneg mismatches', vlan:'Ports without their VLAN', maintenance:'Switches in maintenance mode', configs:'Configurations that disagree', own:'What switches do otherwise than their configuration says'};
  setFilterInfo(labels[kind]);
}
function filterByDevice(dev){
  if(!dev) return;
  dev = String(dev).toLowerCase();
  document.querySelectorAll('.summary-card').forEach(function(c){ c.classList.remove('active'); });
  Array.prototype.slice.call(document.querySelectorAll('#fct tbody tr')).forEach(function(r){
    if(r.querySelector('.empty')) return;
    var d=(r.getAttribute('data-devices')||'').toLowerCase().split(' ');
    r.style.display = (d.indexOf(dev)>-1) ? '' : 'none';
  });
  var cs=document.getElementById('clearSearchBtn'); if(cs) cs.style.display='inline-block';
  setFilterInfo('Device: '+dev);
}
function clearDeviceSearch(){ showAllRows(); }
async function runAnalysis(){
  var b=document.getElementById('run-analysis'); var o=b.innerHTML;
  b.disabled=true; b.innerHTML='<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" style="animation:spin 1s linear infinite"><path d="M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4Z"/></svg> Running...';
  try {
    var baseline = typeof window.nfaCaptureAnalysisState === 'function'
      ? await window.nfaCaptureAnalysisState('fabric-check') : null;
    var response = await fetch('/trigger-monitor?scope=fabric-check',{
      method:'POST', headers:{'Content-Type':'application/json'}
    });
    var data = await response.json();
    if(!response.ok || !data || data.status!=='success' || !data.trigger_id || data.scope!=='fabric-check'){
      throw new Error((data && data.message) || 'Failed to trigger analysis.');
    }
    if(typeof window.waitForNfaAnalysisCompletion === 'function'){
      await window.waitForNfaAnalysisCompletion(
        baseline, {scope:'fabric-check', pipelineId:data.trigger_id});
    }else{
      await new Promise(function(resolve){ setTimeout(resolve,35000); });
    }
    location.reload();
  }catch(error){
    b.disabled=false; b.innerHTML=o;
    alert('Analysis did not complete: '+(error.message||error));
  }
}
function csvEsc(v){ v=(v==null?'':String(v)); return '"'+v.replace(/"/g,'""')+'"'; }
function tableCSV(tid){
  var t=document.getElementById(tid); if(!t||!t.tHead||!t.tBodies.length) return [];
  var rows=[Array.prototype.slice.call(t.tHead.rows[0].cells).map(function(c){ return (c.innerText||'').trim().replace(/\\s+/g,' '); })];
  Array.prototype.slice.call(t.tBodies[0].rows).forEach(function(r){
    if(r.style.display==='none' || r.querySelector('.empty')) return;
    if(r.classList.contains('tf-hidden')) return;
    rows.push(Array.prototype.slice.call(r.cells).map(function(c){ return (c.innerText||'').trim().replace(/\\s+/g,' '); }));
  });
  return rows;
}
function downloadCSV(){
  var out=[];
  [['Findings (link & port consistency)','fct'],
   ['Fabric MTU Distribution','mtut']].forEach(function(sec){
    var body=tableCSV(sec[1]), table=document.getElementById(sec[1]);
    // About the whole fabric, and hidden under an Analysis Scope
    if(table && table.closest('.nfa-lifecycle-global-only')) return;
    out.push([sec[0]]);
    if(body.length<=1){ out.push(['(no rows)']); }
    else { body.forEach(function(r){ out.push(r); }); }
    out.push([]);
  });
  var csv=out.map(function(r){ return r.map(csvEsc).join(','); }).join('\\n');
  var d=new Date(), pad=function(n){ return (n<10?'0':'')+n; };
  var ts=d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate())+'_'+pad(d.getHours())+'-'+pad(d.getMinutes());
  var blob=nfaCSV(csv); var a=document.createElement('a');
  a.href=URL.createObjectURL(blob); a.download='Fabric_Check_Analysis_'+ts+'.csv'; document.body.appendChild(a); a.click(); a.remove();
}
document.addEventListener('DOMContentLoaded', function(){
  if(window.jQuery){
    var $s=jQuery('#deviceSearch'); var opts='<option value=""></option>';
    var escHtml=function(s){ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); };
    FC_DEVICES.forEach(function(dv){ opts+='<option value="'+escHtml(dv)+'">'+escHtml(dv)+'</option>'; });
    $s.html(opts);
    $s.select2({placeholder:'Search Device...', allowClear:true, width:'200px', dropdownAutoWidth:true});
    $s.on('select2:select', function(e){ filterByDevice(e.params.data.id); });
    $s.on('select2:clear', function(){ clearDeviceSearch(); });
  }
});
</script>
<script src="/css/local-time.js?v=20261226-2"></script>
<script src="/p2p-alias.js"></script>
<script src="/css/table-filter.js?v=20270101-tf-10"></script>
<script src="/css/csv-file.js?v=20261229-1"></script>
<script src="/css/map-link.js?v=20261225-1"></script>
<script src="/css/analysis-guard.js?v=20260731-analysis-3"></script>
</body>
</html>"""


def main():
    analyzer = FabricCheckAnalyzer(RESULT_DIR)
    analyzer.analyze()
    output_file = os.path.join(RESULT_DIR, OUTPUT_HTML)
    analyzer.export_html(output_file)

    counts = analyzer.summary_counts()
    print("Fabric check analysis complete:")
    print("  Devices covered      : %d/%d" % (
        counts["devices_covered"], counts["devices_expected"]))
    print("  Links checked        : %d" % counts["links_checked"])
    print("  MTU mismatches       : %d" % counts["mtu_mismatches"])
    print("  Speed mismatches     : %d" % counts["speed_mismatches"])
    print("  Config != running MTU: %d" % counts["config_mtu_mismatches"])
    print("  Ports without a VLAN : %d" % counts["vlans_missing"])
    print("  In maintenance mode  : %d" % counts["maintenance_modes"])
    print("  Not as configured    : %d" % counts["not_as_configured"])
    print("  Configs disagree     : %d" % counts["configs_disagree"])
    print("  Ports seen           : %d" % counts["ports_seen"])
    print("  -> %s" % output_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
