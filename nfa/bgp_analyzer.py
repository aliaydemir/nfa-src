#!/usr/bin/env python3
"""
BGP Neighbor Health Analyzer for NFA Enhanced Monitoring

Analyzes BGP neighbor status, detects problems, and provides insights

Copyright (c) 2024 LLDPq Project
Licensed under MIT License - see LICENSE file for details
"""

import ipaddress
import hashlib
import os
import re
import json
import math
import time
import html
import tempfile

import analysis_events
import analysis_sidecar
import export_artifacts
import bgp_thresholds
import port_links
from analysis_state import past_events
from report_time import local_time
from collections import Counter
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Dict, List, Any, Optional, NamedTuple
from dataclasses import dataclass

try:
    import yaml
except Exception:
    yaml = None

try:
    from device_names import canonical
except Exception:
    def canonical(_n):
        return _n

class BGPState(Enum):
    """BGP neighbor states"""
    ESTABLISHED = "established"
    IDLE = "idle"
    ACTIVE = "active"
    CONNECT = "connect"
    OPENSENT = "opensent"
    OPENCONFIRM = "openconfirm"
    UNKNOWN = "unknown"

class BGPHealth(Enum):
    """BGP neighbor health levels"""
    HEALTHY = "healthy"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"
    # Never up, and nobody at the other end yet: no fault
    WAITING = "waiting"


# The table draws a window of its rows (PAGE_ROWS of html/css/row-window.js).
# Rows behind it are rendered hidden: a browser that has to lay out 25,000 of
# them first took 16 seconds to open the page.
ROW_WINDOW = 2000


def _atomic_write(path: str, content: str) -> None:
    """Write ``content`` to ``path`` atomically (tempfile + fsync + replace).

    A concurrent web reader or a mid-write kill never sees a truncated file;
    the previous complete version is kept until the replace succeeds.
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.", suffix=".tmp", dir=directory
    )
    try:
        # Web-served output: nginx must always retain read access, so lift
        # mkstemp's private 0600 (and any inherited restrictive mode).
        mode = (os.stat(path).st_mode & 0o7777) if os.path.exists(path) else 0o664
        os.fchmod(descriptor, mode | 0o644)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        if path.endswith(".json"):
            # Validation handshake: lets the post-run JSON validator prove
            # these bytes intact by hash instead of re-parsing the document.
            analysis_sidecar.publish_digest(
                path, hashlib.sha256(content.encode("utf-8")).hexdigest()
            )
    except BaseException:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def coerce_bgp_state(value: Any) -> BGPState:
    """Normalize serialized/current BGP states without guessing established."""
    if isinstance(value, BGPState):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower().replace("_", "")
        if normalized.startswith("bgpstate."):
            normalized = normalized.split(".", 1)[1]
        try:
            return BGPState(normalized)
        except ValueError:
            pass
    return BGPState.UNKNOWN

def get_enum_value(obj):
    """Safely get value from enum or return string as-is"""
    if hasattr(obj, 'value'):
        return obj.value
    return str(obj)

def shut_at_the_other_end(current_stats, cables=None, port_of=None):
    """{(device, VRF, neighbor as its row names it): the switch that has shut this session on purpose}.

    The other end of such a session only says that it is down. Between two switches with two cables, or
    with a session for each tenant, one can be shut and another one lost: it has the VRF of the one that is
    shut, and where more are down than shut, it is the one at the far end of that cable (*cables*: the
    neighbors of lldp_neighbors.json), or the one that was told so. *port_of*: the port of a switch whose link
    leads to an address, for the sessions that are configured with one.
    """
    cables = {str(device).casefold(): ports for device, ports in (cables or {}).items() if isinstance(ports, dict)}
    shut, down = {}, {}
    for device, stats in current_stats.items():
        for row in stats.get("neighbors") or () if isinstance(stats, dict) else ():
            if not isinstance(row, dict) or coerce_bgp_state(row.get("state")) == BGPState.ESTABLISHED:
                continue
            here, name, vrf = str(device).casefold(), str(row.get("neighbor_name") or row.get("neighbor_ip") or "?"), row.get("vrf") or "default"
            peer, named, rest = name.partition("(")
            port = str(row.get("interface") or rest.rstrip(")") or peer)
            port = port_of and port_of(device, port, vrf) or port
            far = cables.get(here, {}).get(port) or {}
            # FRR can have forgotten who was behind the port, and of a session that never came up it does not know
            peer = peer if named or not far.get("device") else str(far["device"])
            if row.get("admin_down"):
                shut.setdefault((here, peer.casefold(), vrf), {})[name] = (device, far.get("port"))
            else:
                told = "administrative shutdown" in str(row.get("last_reset") or "").lower()
                down.setdefault((peer.casefold(), here, vrf), {})[name] = (device, port, told)
    found = {}
    for pair, closed in shut.items():
        lost = down.get(pair) or {}
        # What is shut at both ends explains none that the other end has lost. And where the switch that has shut some has
        # lost others, a cable is broken beside them: the other end can have forgotten the session that was shut long ago
        if down.get((pair[1], pair[0], pair[2])) or len(lost) > len(closed) - len(shut.get((pair[1], pair[0], pair[2])) or ()):
            ends = {port for _device, port in closed.values() if port}
            lost = {name: at for name, at in lost.items() if at[1] in ends or at[2]}
        found.update({(at[0], pair[2], name): next(iter(closed.values()))[0] for name, at in lost.items()})
    return found


@dataclass
class BGPNeighbor:
    """BGP neighbor information"""
    hostname: str
    neighbor_name: str
    neighbor_ip: str
    version: int
    asn: int
    messages_received: int
    messages_sent: int
    table_version: int
    in_queue: int
    out_queue: int
    uptime: str
    state: BGPState
    prefixes_received: int
    prefixes_sent: int
    description: str
    interface: Optional[str] = None
    vrf: str = "default"
    address_family: str = "unknown"
    down_since: Optional[float] = None
    flaps_24h: int = 0
    flaps_1h: int = 0
    flaps_estimated: bool = False
    msg_rcvd_per_min: Optional[float] = None
    # "Idle (Admin)": shut down on purpose, not a failed session.
    admin_down: bool = False
    # Of a "listen range": not in the configuration, and gone with its host.
    dynamic: bool = False
    # The peer takes no part in this address family.
    not_spoken: bool = False
    # From the neighbor detail, None when the collector did not send it: the
    # timers the session runs with and the configured ones (seconds), and
    # why and when the session was last reset.
    keepalive: Optional[int] = None
    hold_time: Optional[int] = None
    configured_keepalive: Optional[int] = None
    configured_hold_time: Optional[int] = None
    last_reset: Optional[str] = None
    last_reset_at: Optional[float] = None
    peer_hostname: Optional[str] = None
    bfd: Optional[bool] = None
    bfd_state: Optional[str] = None     # "up", "down", "admindown"
    bfd_since: Optional[int] = None
    # An established session without its BFD: whether NFA has seen that up, the first
    # of the scans in a row that saw it down, whether it counts, and whether the
    # Timeline has it.
    bfd_worked: bool = False
    bfd_with: Optional[str] = None
    bfd_look: Optional[float] = None
    bfd_down: bool = False
    bfd_event: bool = False
    # The session runs with the timers it was established with: the
    # configured ones apply after its next reset (see mark_pending_timers).
    timers_pending: bool = False
    # Non-flap reasons behind the neighbor alert at the time of collection.
    neighbor_issues: Optional[List[str]] = None
    # A session that brings nothing any more: what it brought before and who
    # did, since when it is up without any, the first of the scans in a row
    # that saw that, whether it counts, and whether the Timeline has it.
    prefixes_before: Optional[int] = None
    prefixes_from: Optional[str] = None
    no_prefixes_since: Optional[float] = None
    no_prefixes_look: Optional[float] = None
    no_prefixes: bool = False
    prefixes_event: bool = False
    # Of a session that is not established: NFA has seen it up. FRR forgets that with each start and prints "never".
    was_up: bool = False
    # Nobody has ever seen it up, and its port has had no link either: the switch or server behind it is still to come.
    not_up_yet: bool = False
    # The switch at the other end, where somebody has shut it.
    shut_there: Optional[str] = None
    # The neighbor is no switch of the inventory: a server that is switched off is no outage for ever.
    a_host: bool = False
    # Of a lost session, the grade it has at the time of this analysis.
    health: Optional[str] = None

@dataclass
class EVPNStats:
    """EVPN statistics for a device"""
    hostname: str
    total_vnis: int = 0
    l2_vnis: int = 0
    l3_vnis: int = 0
    type2_routes: int = 0  # MAC/IP routes
    type3_routes: Optional[int] = None  # one for each VNI and VTEP that BUM traffic is replicated to
    type5_routes: int = 0  # IP prefix routes
    vni_details: List[Dict] = None
    route_rows_emitted: int = 0
    route_rows_total: Optional[int] = None
    route_cap: Optional[int] = None
    routes_truncated: bool = False
    route_metadata_status: str = "legacy"
    
    def __post_init__(self):
        if self.vni_details is None:
            self.vni_details = []


class BGPAnalyzer:
    """BGP neighbor health and status analyzer"""
    
    # BGP health thresholds
    DEFAULT_THRESHOLDS = {
        "bgp_down_minutes": 5.0,           # Configured transient/down boundary
        "high_queue_threshold": 10,        # Warning if queue >= 10
        # Prefix and message-ratio expectations are topology/policy specific.
        # Keep them disabled unless an operator explicitly opts in via env.
        "low_prefix_threshold": 0,
        "message_ratio_threshold": 0.0,
        **bgp_thresholds.DEFAULTS,
        "history_retention_hours": 24       # Keep 24 hours of historical data
    }

    # Flap events stay SPARSE (only non-zero deltas), 24h-windowed and capped
    # per host so bgp_history.json keeps its counters-only scale.  Past the
    # cap older events are folded per session and hour, not dropped, so a
    # 24h count is not cut short on a host that flaps a lot.
    FLAP_EVENTS_MAX_PER_HOST = 200
    FLAP_EVENTS_HARD_MAX_PER_HOST = 2000
    # Uptime-fallback margin: a parsed uptime this close to the elapsed poll
    # interval is clock skew, not evidence of a session reset.
    FLAP_UPTIME_SKEW_SECONDS = 60
    # Two samples of an hourly schedule, or around one missed half-hourly
    # run, are a little more than an hour apart. Their drops still count as
    # this hour's; without the slack such a schedule reported none.
    FLAP_HOUR_SLACK_SECONDS = 900
    # Update-storm rates over a window shorter than this are dominated by
    # sampling noise (a single burst reads as a huge per-minute rate).
    STORM_MIN_ELAPSED_SECONDS = 120
    # The quiet rate older versions assumed for a session until it fell under
    # it: the keepalives of a 3 s timer. A session that never did, one with
    # faster timers or steady traffic, was then a storm in every collection;
    # on one fabric the same 792 sessions were, at a steady 82 msgs/min. A
    # session is now held against the lowest rate it was itself measured at.
    # The value still judges the events written before a quiet rate was
    # recorded, and names the ones older versions judged against it.
    STORM_ASSUMED_QUIET_RATE = 20.0
    # A busy session was quiet once: one with the table of an Internet provider gets a hundred updates a
    # minute, now half and now twice as many. A storm is this many times its usual rate too, a geometric
    # mean that follows slowly: what goes on for days is how it is.
    STORM_TIMES_USUAL = 3
    STORM_USUAL_SCANS = 200
    # A session without the prefixes it had: after a week that is how it is.
    # Two scans in a row have to see it, not two looks at one moment, and a
    # session that came up a moment ago may still wait for its routes.
    NO_PREFIXES_SECONDS = 7 * 86400
    SECOND_LOOK_SECONDS = 240
    SETTLE_SECONDS = 300

    def __init__(self, data_dir="monitor-results"):
        self.data_dir = data_dir
        self.bgp_history = {}  # hostname -> BGP historical data
        self.current_bgp_stats = {}  # hostname -> current BGP neighbors
        self.cycle_events = []  # down-count transitions THIS run (Timeline)
        self.reached_vnis = {}  # hostname -> L2 VNIs that have had a remote VTEP
        self.far_vnis = {}  # hostname -> those of them with one that is behind no neighbor of its own
        self.isolated_vnis = {}  # hostname -> {VNI: since when it has none}
        self.evpn_peers = {}  # hostname -> the neighbors of its EVPN sessions
        self.bgp_peers = {}  # hostname -> the switches that it has a session of any kind with
        self.switches = set()  # the inventory, by the first label of the names
        self.bringing = {}  # (VRF, family, AS) -> the neighbors outside of it that bring prefixes
        self._last_lldp, self._never_linked, self._addresses = None, {}, {}  # the last LLDP check; hostname -> the ports that never had a link, and its addresses
        # Session-flap tracking (slim: 3 ints per peer, sparse events only).
        self.flap_baselines = {}  # hostname -> {"vrf|neighbor": {dropped, established, ts}}
        self.flap_events = {}  # hostname -> [{ts, vrf, neighbor, count, estimated?}]
        self.update_storms = {}  # hostname -> [{ts, vrf, neighbor, rate, severity}]
        self.storm_changes = {}  # the switch that was asked about a storm -> the routes that came and went
        # {"networks": of these, "once": whether each of them changed once}, as the scan before had it and as this one has it
        self.storm_seen, self.storm_now = {}, None
        self.cycle_msg_rates = {}  # THIS run only: hostname -> {"vrf|neighbor": msgs/min}
        self.current_evpn_stats = {}  # hostname -> EVPN statistics
        self.thresholds = self.DEFAULT_THRESHOLDS.copy()
        self.collection_coverage = {
            "expected_devices": 0,
            "current_bgp_devices": 0,
            "current_evpn_devices": 0,
            "unavailable_bgp_devices": [],
            "unavailable_evpn_devices": [],
        }
        self._load_configured_thresholds()
        
        # Ensure bgp-data and evpn-data directories exist
        os.makedirs(f"{self.data_dir}/bgp-data", exist_ok=True)
        os.makedirs(f"{self.data_dir}/evpn-data", exist_ok=True)
        
        # Load historical data
        self.load_bgp_history()

    def _load_configured_thresholds(self):
        """Load operational thresholds without depending on notification enablement."""
        candidates = [
            os.environ.get("NFA_NOTIFICATIONS_FILE"),
            os.path.join(os.path.dirname(os.path.abspath(self.data_dir)), "notifications.yaml"),
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "notifications.yaml"),
        ]
        if yaml is not None:
            for path in candidates:
                if not path or not os.path.isfile(path):
                    continue
                try:
                    with open(path, "r", encoding="utf-8") as handle:
                        config = yaml.safe_load(handle) or {}
                    network = config.get("thresholds", {}).get("network", {})
                    self.thresholds.update(bgp_thresholds.resolve(network, warn=print))
                    try:
                        value = float(network.get("bgp_down_minutes", self.thresholds["bgp_down_minutes"]))
                    except (ValueError, TypeError, OverflowError):
                        break  # A bad down interval must not override session thresholds.
                    if value >= 0:
                        self.thresholds["bgp_down_minutes"] = value
                    break
                except (OSError, TypeError, ValueError, AttributeError):
                    continue

        for env_name, key in (
            ("BGP_DOWN_MINUTES", "bgp_down_minutes"),
            ("BGP_HIGH_QUEUE_THRESHOLD", "high_queue_threshold"),
            ("BGP_LOW_PREFIX_THRESHOLD", "low_prefix_threshold"),
            ("BGP_MESSAGE_RATIO_THRESHOLD", "message_ratio_threshold"),
        ):
            raw = os.environ.get(env_name)
            if raw is None:
                continue
            try:
                value = float(raw)
                if value >= 0:
                    self.thresholds[key] = value
            except ValueError:
                continue

    def load_bgp_history(self):
        """Load historical BGP data"""
        try:
            with open(f"{self.data_dir}/bgp_history.json", "r") as f:
                data = json.load(f)
                self.bgp_history = data.get("bgp_history", {})
                self.current_bgp_stats = data.get("current_bgp_stats", {})
                saved_coverage = data.get("collection_coverage")
                if isinstance(saved_coverage, dict):
                    self.collection_coverage.update(saved_coverage)
                # Flap sidecar keys are optional (pre-upgrade history files).
                flap_baselines = data.get("flap_baselines")
                if isinstance(flap_baselines, dict):
                    self.flap_baselines = flap_baselines
                flap_events = data.get("flap_events")
                if isinstance(flap_events, dict):
                    self.flap_events = flap_events
                update_storms = data.get("update_storms")
                if isinstance(update_storms, dict):
                    self.update_storms = update_storms
                for name in ("reached_vnis", "far_vnis", "isolated_vnis", "evpn_peers", "bgp_peers"):
                    if isinstance(data.get(name), dict):
                        setattr(self, name, data[name])
                if isinstance(data.get("storm_seen"), dict):
                    self.storm_seen = data["storm_seen"]

                # One-time trim of the legacy schema, which embedded the full
                # neighbor list in every history snapshot: drop it so the next
                # save rewrites the file at counter scale.
                for entries in self.bgp_history.values():
                    if isinstance(entries, list):
                        for entry in entries:
                            if isinstance(entry, dict):
                                entry.pop("neighbors", None)

                # Clean old data (older than retention period)
                self.cleanup_old_history(data.get("last_update"))
        except (FileNotFoundError, json.JSONDecodeError):
            print("No previous BGP history found, starting fresh")
    
    def save_bgp_history(self):
        """Save BGP history to file"""
        try:
            data = {
                "bgp_history": self.bgp_history,
                "current_bgp_stats": self.current_bgp_stats,
                "collection_coverage": self.collection_coverage,
                "flap_baselines": self.flap_baselines,
                "flap_events": self.flap_events,
                "update_storms": self.update_storms,
                "reached_vnis": self.reached_vnis,
                "far_vnis": self.far_vnis,
                "isolated_vnis": self.isolated_vnis,
                "evpn_peers": self.evpn_peers,
                "bgp_peers": self.bgp_peers,
                "storm_seen": self.storm_seen if self.storm_now is None else self.storm_now,
                "last_update": time.time()
            }
            # Atomic write: a mid-write kill must never truncate the history
            # file, or per-neighbor down_since is lost and a long-down neighbor
            # gets re-stamped down_since=now (CRITICAL downgraded to WARNING).
            _atomic_write(
                f"{self.data_dir}/bgp_history.json",
                json.dumps(data, indent=2),
            )
        except Exception as e:
            print(f"Error saving BGP history: {e}")
        # Timeline sidecar (best-effort; publish_events never raises).
        analysis_events.publish_events(
            self.data_dir, "bgp", self.cycle_events)
    
    def cleanup_old_history(self, written=None):
        """Remove history entries older than retention period"""
        current_time = time.time()
        retention_seconds = self.thresholds["history_retention_hours"] * 3600
        
        for hostname in list(self.bgp_history.keys()):
            if hostname in self.bgp_history:
                filtered_entries = []
                for entry in self.bgp_history[hostname]:
                    timestamp = entry.get('timestamp', 0)
                    
                    # Handle different timestamp formats
                    try:
                        if isinstance(timestamp, str):
                            # Parse ISO format: '2025-08-01T03:26:51.970342'
                            if 'T' in timestamp:
                                entry_time = datetime.fromisoformat(timestamp.replace('Z', '+00:00')).timestamp()
                            else:
                                entry_time = float(timestamp)
                        else:
                            entry_time = float(timestamp)
                        
                        if current_time - entry_time <= retention_seconds:
                            filtered_entries.append(entry)
                    except (ValueError, TypeError):
                        # Skip entries with invalid timestamps
                        continue
                
                self.bgp_history[hostname] = filtered_entries

                # Remove hostname if no history left
                if not self.bgp_history[hostname]:
                    del self.bgp_history[hostname]

        # Flap/storm sidecar keys follow the same retention: events keep a
        # 24h window with a per-host cap, and baselines for hosts whose
        # history fully expired (or that were retired) are dropped with them.
        for event_map in (self.flap_events, self.update_storms):
            for hostname in list(event_map.keys()):
                events = [
                    event for event in (event_map.get(hostname) or [])
                    if isinstance(event, dict)
                    and isinstance(event.get("ts"), (int, float))
                    and not isinstance(event.get("ts"), bool)
                    and current_time - float(event["ts"]) <= retention_seconds
                ]
                past_events(events, current_time, written)
                events.sort(key=lambda event: float(event["ts"]))
                if event_map is self.flap_events:
                    events = self._bounded_flap_events(events, current_time)
                else:
                    events = [
                        event for event in events
                        if not self.storm_judged_against_assumed_rate(event)
                    ]
                    events = self._bounded_storm_events(events, current_time)
                if events:
                    event_map[hostname] = events
                else:
                    del event_map[hostname]
        for hostname in list(self.flap_baselines.keys()):
            if hostname not in self.bgp_history:
                del self.flap_baselines[hostname]

    def parse_bgp_output(self, bgp_data: str) -> List[BGPNeighbor]:
        """Parse BGP neighbor output from vtysh command"""
        neighbors = []
        neighbor_dict = {}  # Track unique neighbors per VRF, keep last seen
        
        lines = bgp_data.strip().split('\n')
        current_vrf = instance_vrf = "default"
        current_address_family = "unknown"
        local_asn = None
        
        for i, line in enumerate(lines):
            line = line.strip()
            
            # FRR 7.5 (Cumulus 5.0 to 5.5) names the VRF only on a line of its
            # own, above the summaries of its address families.
            instance_match = re.fullmatch(r'Instance (\S+):', line)
            if instance_match:
                instance_vrf = instance_match.group(1)
                continue
            
            # FRR omits ``(VRF ...)`` from default-VRF headings, for example
            # ``IPv4 Unicast Summary:`` and ``L2VPN EVPN Summary:``.  Reset
            # both dimensions at every heading so the same peer in different
            # address families is not collapsed under ``default/unknown``.
            summary_match = re.fullmatch(
                r'(.+?)\s+Summary(?:\s+\(VRF\s+([^\)]+)\))?:?',
                line,
                re.IGNORECASE,
            )
            if summary_match:
                current_address_family = summary_match.group(1).strip()
                current_vrf = (
                    summary_match.group(2).strip()
                    if summary_match.group(2) else instance_vrf
                )
                continue
            
            # Extract local AS number
            asn_match = re.search(r'local AS number (\d+)', line)
            if asn_match:
                local_asn = int(asn_match.group(1))
                # Some FRR versions put the VRF only on the router-identifier
                # line rather than in the preceding summary heading.
                router_vrf_match = re.search(
                    r'\bVRF\s+([^\s,)]+)', line, re.IGNORECASE
                )
                if router_vrf_match:
                    current_vrf = router_vrf_match.group(1).rstrip(':')
                continue
            
            # Parse neighbor entries (skip header lines)
            # Let integer conversion below identify summary rows.  Restricting
            # the first token to hostname characters drops valid IPv6 peers.
            if line:
                parts = line.split()
                if parts and parts[0].lower() == "neighbor":
                    continue
                if len(parts) >= 10:
                    # In the place of a number: the peer takes no part in this address family, or no
                    # policy lets the routes in or out. The session is up.
                    not_spoken = "NoNeg" in parts[9:11]
                    parts[9:11] = ["0" if part in ("NoNeg", "(Policy)") else part for part in parts[9:11]]

                    try:
                        # FRR marks a dynamic (listen-range) neighbor with a
                        # leading "*"; the JSON summary names it without.
                        neighbor_name = parts[0].lstrip("*") or parts[0]
                        version = int(parts[1])
                        neighbor_asn = int(parts[2])
                        msg_rcvd = int(parts[3])
                        msg_sent = int(parts[4])
                        tbl_ver = int(parts[5])
                        in_q = int(parts[6])
                        out_q = int(parts[7])
                        uptime = parts[8]
                        
                        # Parse state and prefix count
                        state_pfx = parts[9] if len(parts) > 9 else "Unknown"
                        # "Idle (Admin)" and "Idle (PfxCt)" carry the reason
                        # as a token of its own, before PfxSnt.
                        state_reason = ""
                        after_state = 10
                        if len(parts) > 10 and re.fullmatch(r"\([A-Za-z]+\)", parts[10]):
                            state_reason = parts[10].strip("()").lower()
                            after_state = 11
                        pfx_sent = 0
                        description_start = after_state
                        if len(parts) > after_state:
                            try:
                                pfx_sent = int(parts[after_state])
                                description_start = after_state + 1
                            except ValueError:
                                # Older FRR output omits PfxSnt; token 10 is
                                # already the optional description.
                                pass
                        description = (
                            " ".join(parts[description_start:])
                            if len(parts) > description_start else "N/A"
                        )
                        
                        # Determine state and prefix count
                        try:
                            pfx_rcvd = int(state_pfx)
                            state = BGPState.ESTABLISHED
                        except ValueError:
                            state = coerce_bgp_state(state_pfx)
                            pfx_rcvd = 0
                        
                        # Extract interface from neighbor name if present
                        interface = None
                        interface_match = re.search(r'\(([^)]+)\)', neighbor_name)
                        if interface_match:
                            interface = interface_match.group(1)
                            neighbor_ip = neighbor_name.split('(')[0]
                        else:
                            neighbor_ip = neighbor_name
                        
                        # Store neighbor (overwrite if duplicate IP found - keep last seen)
                        neighbor = BGPNeighbor(
                            hostname="",  # Will be set by caller
                            neighbor_name=neighbor_name,
                            neighbor_ip=neighbor_ip,
                            version=version,
                            asn=neighbor_asn,
                            messages_received=msg_rcvd,
                            messages_sent=msg_sent,
                            table_version=tbl_ver,
                            in_queue=in_q,
                            out_queue=out_q,
                            uptime=uptime,
                            state=state,
                            prefixes_received=pfx_rcvd,
                            prefixes_sent=pfx_sent,
                            description=description,
                            interface=interface,
                            vrf=current_vrf,
                            address_family=current_address_family,
                            admin_down=state_reason == "admin",
                            dynamic=parts[0].startswith("*"),
                            not_spoken=not_spoken,
                        )
                        
                        # A peer can legitimately appear in multiple VRFs and
                        # multiple address-family summary sections.
                        neighbor_dict[(
                            current_vrf,
                            current_address_family,
                            neighbor_name,
                        )] = neighbor
                        
                    except (ValueError, IndexError) as e:
                        print(f"Error parsing BGP neighbor line: {line}, Error: {e}")
                        continue
        
        # Return unique rows within each VRF and address-family summary.
        return list(neighbor_dict.values())

    @staticmethod
    def declared_neighbor_total(bgp_data: str) -> Optional[int]:
        """Return the sum of FRR per-summary totals, or None when absent."""
        totals = re.findall(
            r"Total number of neighbors\s+(\d+)\b", bgp_data, re.IGNORECASE
        )
        if not totals:
            # FRR can report an empty table with this line, one per VRF,
            # instead of a numeric footer. Do not infer zero from arbitrary
            # diagnostics.
            lines = [line for line in bgp_data.splitlines() if line.strip()]
            if lines and all(re.fullmatch(
                    r"\s*%?\s*no\s+(?:bgp\s+)?neighbors(?:\s+found)?(?:\s+in\s+vrf\s+\S+?)?\.?\s*",
                    line, re.IGNORECASE) for line in lines):
                return 0
            return None
        return sum(int(value) for value in totals)
    
    def assess_neighbor_health(self, neighbor: BGPNeighbor) -> BGPHealth:
        """Assess health of a BGP neighbor"""

        if neighbor.state == BGPState.UNKNOWN:
            return BGPHealth.UNKNOWN

        if neighbor.state != BGPState.ESTABLISHED:
            if neighbor.admin_down or neighbor.shut_there:
                # An operator shut this session, here or at the other end;
                # however long ago, it is not an outage.
                return BGPHealth.WARNING
            if neighbor.not_up_yet:
                return BGPHealth.WAITING
            duration = (
                None
                if neighbor.uptime.lower() == "never"
                else self.parse_uptime(neighbor.uptime)
            )
            if duration is None and neighbor.down_since is not None:
                try:
                    duration = timedelta(
                        seconds=max(0.0, time.time() - float(neighbor.down_since))
                    )
                except (TypeError, ValueError):
                    duration = None
            threshold = timedelta(minutes=self.thresholds["bgp_down_minutes"])
            if duration is not None and duration >= threshold:
                return BGPHealth.WARNING if neighbor.a_host and duration >= self.HOST_IS_GONE else BGPHealth.CRITICAL
            return BGPHealth.WARNING

        return (
            BGPHealth.WARNING
            if self.established_neighbor_issues(neighbor)
            else BGPHealth.HEALTHY
        )

    def established_neighbor_issues(self, neighbor: BGPNeighbor) -> List[str]:
        """Return policy-enabled health signals for an established neighbor."""
        issues = []
        queue_threshold = self.thresholds["high_queue_threshold"]
        if queue_threshold > 0 and (
            neighbor.in_queue >= queue_threshold or neighbor.out_queue >= queue_threshold
        ):
            issues.append("high_queue")

        prefix_threshold = self.thresholds["low_prefix_threshold"]
        if prefix_threshold > 0 and neighbor.prefixes_received < prefix_threshold:
            issues.append("low_prefixes")

        ratio_threshold = self.thresholds["message_ratio_threshold"]
        if (
            ratio_threshold > 0
            and neighbor.messages_sent > 0
            and neighbor.messages_received > 0
        ):
            ratio = min(neighbor.messages_sent, neighbor.messages_received) / max(
                neighbor.messages_sent, neighbor.messages_received
            )
            if ratio < ratio_threshold:
                issues.append("message_ratio")
        if neighbor.no_prefixes:
            issues.append("no_prefixes")
        if neighbor.bfd_down:
            issues.append("bfd_down")
        # A session that is up again after dropping is not healthy: the flap
        # thresholds decide, the same ones the anomaly list uses.
        if self.flap_severity(int(neighbor.flaps_1h or 0)):
            issues.append("session_flaps")
        return issues
    
    def note_the_others(self, stats, switches):
        """What the scan before saw of neighbors that are no *switches* of the inventory: who brought prefixes.

        A switch that it did not read counts with what it had for an hour: one that is dead for
        a day says nothing about the firewall behind it.
        """
        self.switches = {str(name).lower().partition(".")[0] for name in switches}
        for device in stats.values():
            if isinstance(device, dict):
                known = device.get("last_known_stats") or device
                if known is device or time.time() - (known.get("captured_ns") or 0) / 1e9 < 3600:
                    for row in known.get("neighbors") or []:
                        self._note_who_brings(row)

    def _note_who_brings(self, row):
        host = self.peer_host(row)
        if row.get("prefixes_received") and str(host).lower().partition(".")[0] not in self.switches:
            self.bringing.setdefault((row.get("vrf"), row.get("address_family"), row.get("asn")), set()).add(host or row.get("neighbor_ip"))

    @staticmethod
    def peer_host(row):
        """The name of the neighbor, None for one that is known by its address or port alone."""
        name, named, _ = str(row.get("neighbor_name") or "").partition("(")
        return row.get("peer_hostname") or (name if named else None)

    # A server that speaks BGP and is off is critical on its first day, and a warning after that
    HOST_IS_GONE = timedelta(days=1)
    # What FRR says of a session whose neighbor it has no route to: 5.9, and 5.19
    NO_ROUTE_TO_IT = ("waiting for nht", "no path to specified neighbor", "socket error")

    def _nobody_there_yet(self, hostname, neighbor):
        """A session that no scan has seen up and FRR neither, and whose cable has had no link since the switch started.

        With a link it is a fault all the same: the two ends do not agree.
        """
        if neighbor.admin_down or neighbor.was_up or neighbor.prefixes_before or neighbor.uptime.lower() != "never":
            return False
        if hostname not in self._never_linked:
            states = {port: str((row or {}).get("oper") or "") for port, row in (self._lldp("ports").get(hostname) or {}).items()}
            self._never_linked[hostname] = port_links.never_linked(self.data_dir, hostname, states)
        port = neighbor.interface or neighbor.neighbor_name
        try:
            ipaddress.ip_address(port)
        except ValueError:
            pass
        else:
            port = self._port_of(hostname, port, neighbor.vrf)
            if port is None:
                return str(neighbor.last_reset or "").lower().partition(" (")[0] in self.NO_ROUTE_TO_IT
        return port.partition(".")[0] in self._never_linked[hostname]

    def _port_of(self, hostname, address, vrf):
        """The port of a switch whose link leads to *address*, the one with the other address of its /31 or /30. None for a loopback."""
        try:
            peer = ipaddress.ip_address(address)
        except ValueError:
            return None
        if hostname not in self._addresses:
            self._addresses[hostname] = port_links.addresses(self.data_dir, hostname)
        # Two links with a /31 each lie in one /30: the other address of the /31 first. And two loopbacks beside each other are no link
        near = [(int(ipaddress.ip_address(own)) ^ 1 != int(peer), interface) for own, interface, place in self._addresses[hostname]
                if place == vrf and interface not in ("lo", vrf) and self._same_link(own, peer)]
        return min(near)[1] if near else None

    @staticmethod
    def _same_link(address, peer):
        try:
            return ipaddress.ip_address(address) != peer and peer in ipaddress.ip_network(f"{address}/{30 if peer.version == 4 else 126}", strict=False)
        except ValueError:
            return False

    def _lldp(self, part):
        """The ports or the neighbors of the last LLDP check, {switch: {port: ...}}."""
        if self._last_lldp is None:
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(self.data_dir)), "lldp-results", "lldp_neighbors.json"), encoding="utf-8") as handle:
                    self._last_lldp = json.load(handle)
            except (OSError, ValueError):
                self._last_lldp = {}
        found = self._last_lldp.get(part) if isinstance(self._last_lldp, dict) else None
        return found if isinstance(found, dict) else {}

    def settle_shut_sessions(self):
        """Somebody has shut a session on one switch: a warning there, and it was critical for ever on the other one."""
        current = {host: stats for host, stats in self.current_bgp_stats.items() if stats.get("data_status", "current") == "current"}
        # A switch that was not read in this scan has shut what it had shut before, for an hour: one that is drained for its upgrade starts again
        known = {host: stats.get("last_known_stats") or {} for host, stats in self.current_bgp_stats.items() if host not in current}
        read = {**current, **{host: stats for host, stats in known.items() if time.time() - (stats.get("captured_ns") or 0) / 1e9 < 3600}}
        shut = shut_at_the_other_end(read, self._lldp("neighbors"), self._port_of)
        short, place = lambda name: str(name).lower().partition(".")[0], lambda row: (row.get("vrf") or "default", row.get("address_family"))
        up = {host: [row for row in stats.get("neighbors") or [] if coerce_bgp_state(row.get("state")) == BGPState.ESTABLISHED] for host, stats in read.items()}
        switches = self.switches | set(map(short, current))
        for host, stats in current.items():
            settled = 0
            # Who has no session left is cut off, whoever has shut them: the second spine drained beside the first one. One with a server is
            # none, nor is that with the other switch of an MLAG pair over the peerlink, and EVPN can have sessions of its own
            left = {place(row) for row in up[host] if not str(row.get("interface") or "").startswith("peerlink") and short(self.peer_host(row)) in switches}
            for row in stats.get("neighbors") or []:
                there = shut.get((host, row.get("vrf") or "default", str(row.get("neighbor_name") or row.get("neighbor_ip") or "?")))
                if not there or coerce_bgp_state(row.get("state")) == BGPState.ESTABLISHED:
                    continue
                # A switch that works on with as many as it has shut has taken this one out, and not itself
                closed = sum(bool(other.get("admin_down")) for other in read[there].get("neighbors") or [] if place(other) == place(row))
                if place(row) in left or sum(place(other) == place(row) for other in up[there]) >= closed:
                    row["shut_there"] = there
                    settled += row.get("health") == BGPHealth.CRITICAL.value
                    row["health"] = BGPHealth.WARNING.value
            if settled:
                for counters in (stats, (self.bgp_history.get(host) or [{}])[-1]):
                    counters["critical_neighbors"] = max(0, int(counters.get("critical_neighbors") or 0) - settled)
                    counters["warning_neighbors"] = int(counters.get("warning_neighbors") or 0) + settled

    @staticmethod
    def seen_up(row):
        """Whether the session of this row was up in a scan, or before one that read since when it is down."""
        return bool(row.get("was_up") or row.get("prefixes_before")) or str(row.get("uptime") or "never").lower() != "never"

    def follow_prefixes(self, neighbor, before, now, missed):
        """Note an established session that brings no prefix any more, though it did before.

        A route filter that takes everything leaves the session up and green. It counts once
        a second scan in a row sees it (*missed*: the scan before did not read the switch). A
        session that never brought any, like that of a firewall which only takes the default
        route, has no number from before, and neither has another neighbor on the same port. Of
        servers and firewalls that share an AS one announces and another one does not, and
        that changes in a normal week: they count when none of them brings anything. The routes of
        two address families stand for something that is wrong, a port that is down for instance:
        none is how it should be.
        """
        if re.search(r"unreach|flowspec", neighbor.address_family or "", re.I):
            return
        had, host = before.get("prefixes_received") or before.get("prefixes_before"), self.peer_host(neighbor.__dict__)
        source = before.get("prefixes_from") or self.peer_host(before)
        if neighbor.prefixes_received or not had or source and host and host != source:
            return
        neighbor.prefixes_before, neighbor.prefixes_from = had, source
        neighbor.no_prefixes_since, neighbor.prefixes_event = before.get("no_prefixes_since"), bool(before.get("prefixes_event"))
        if neighbor.state != BGPState.ESTABLISHED:
            return
        up = self.parse_uptime(neighbor.uptime)
        if up is not None and up.total_seconds() < self.SETTLE_SECONDS:
            neighbor.no_prefixes = bool(before.get("no_prefixes"))
            return
        if neighbor.no_prefixes_since is None:
            neighbor.no_prefixes_since = now
        neighbor.no_prefixes_look = (None if missed else before.get("no_prefixes_look")) or now
        seen_twice = before.get("no_prefixes") or now - neighbor.no_prefixes_look >= self.SECOND_LOOK_SECONDS
        # One that does not speak the family any more is another matter than one that has nothing to announce, whatever the others bring
        neighbor.no_prefixes = bool(seen_twice) and not self._long_without_prefixes(neighbor, now) and (
            neighbor.not_spoken or not self._others_bring(neighbor, host))

    def _others_bring(self, neighbor, host):
        return bool(self.switches) and str(host).lower().partition(".")[0] not in self.switches and bool(
            self.bringing.get((neighbor.vrf, neighbor.address_family, neighbor.asn), set()) - {host, neighbor.neighbor_ip})

    def _long_without_prefixes(self, neighbor, now=None):
        since = neighbor.no_prefixes_since
        return since is not None and (time.time() if now is None else now) - since > self.NO_PREFIXES_SECONDS

    def follow_bfd(self, neighbor, before, now, missed):
        """Note an established session whose BFD is down: a neighbor that dies is noticed after the hold time only.

        bgpd ends a session together with its BFD. It comes back without it where something drops the
        packets of BFD, and looks as before. It counts once a second scan in a row sees it. A server or
        a firewall whose BFD never worked has lost nothing, nor has another one at the same port, and
        after a week without it that is how it is; between two switches each of them is one as well.
        """
        host, source = self.peer_host(neighbor.__dict__), before.get("bfd_with") or self.peer_host(before)
        before = {} if host and source and host != source else before
        neighbor.bfd_with = host or source or None
        neighbor.bfd_worked = neighbor.bfd_state != "up" and (before.get("bfd_state") == "up" or bool(before.get("bfd_worked")))
        neighbor.bfd_event = bool(before.get("bfd_event"))
        if neighbor.state != BGPState.ESTABLISHED or neighbor.bfd_state != "down":
            return
        neighbor.bfd_look = (None if missed else before.get("bfd_look")) or now
        switch = str(host).lower().partition(".")[0] in self.switches
        neighbor.bfd_down = (bool(before.get("bfd_down")) or (
            now - neighbor.bfd_look >= self.SECOND_LOOK_SECONDS
            and (neighbor.bfd_worked or "bfd" in (neighbor.last_reset or "").lower() or switch))
        ) and (switch or now - (neighbor.bfd_since or neighbor.bfd_look) <= self.NO_PREFIXES_SECONDS)

    def _bfd_events(self, device, neighbors, now):
        """Sessions of *neighbors*, [(session, its record of the scan before)], that lost their BFD or have it again, for the Timeline."""
        def add(kind, severity, when, text, names):
            listed = sorted(names)
            self.cycle_events.append({"ts": int(when), "severity": severity, "device": device, "object": "bgp", "kind": kind,
                                      "detail": text + ", ".join(listed[:3]) + (f" (+{len(listed) - 3} more)" if len(listed) > 3 else "")})
        lost, back = {}, set()
        for neighbor, before in neighbors:
            if neighbor.bfd_event and neighbor.bfd_state == "up":
                neighbor.bfd_event = False
                back.add(neighbor.neighbor_name)
            elif neighbor.bfd_down and not neighbor.bfd_event:
                neighbor.bfd_event = True
                # Since when, by the clock of the switch, or by the first scan that saw it. Of one that was down
                # when NFA looked for the first time, and whose FRR does not say, nobody knows
                since = neighbor.bfd_since if neighbor.bfd_since and neighbor.bfd_since <= now else neighbor.bfd_look if neighbor.bfd_worked else None
                if since:
                    lost[neighbor.neighbor_name] = since
        if lost:
            add("bgp-bfd-down", "warning", min(lost.values()), "the session is up, and BFD is down with ", lost)
        if back:
            add("bgp-bfd-up", "info", now, "BFD is up again with ", back)

    def _prefix_events(self, device, neighbors, now):
        """What *neighbors*, [(session, its record of the scan before)], lost or have again, for the Timeline."""
        def names(found, text, other_way):
            """"spine-02(swp2) (103 before)", with its family while another one of the session is the *other_way* round."""
            told = {}
            for neighbor in found:
                partly = any(other_way(other) for other, _ in neighbors
                             if (other.vrf, other.neighbor_name) == (neighbor.vrf, neighbor.neighbor_name))
                told.setdefault(neighbor.neighbor_name + (f" {neighbor.address_family}" if partly else ""), text(neighbor))
            listed = [f"{name} ({count})" for name, count in sorted(told.items())]
            return ", ".join(listed[:3]) + (f" (+{len(listed) - 3} more)" if len(listed) > 3 else "")
        lost = [neighbor for neighbor, _ in neighbors if neighbor.no_prefixes and not neighbor.prefixes_event]
        back = [neighbor for neighbor, before in neighbors if before.get("prefixes_event") and neighbor.prefixes_received]
        for neighbor in lost:
            neighbor.prefixes_event = True
        if lost:
            self.cycle_events.append({
                "ts": int(min(neighbor.no_prefixes_since for neighbor in lost)), "severity": "warning", "device": device,
                "object": "bgp", "kind": "bgp-prefixes-lost",
                "detail": "no prefixes any more from " + names(lost, lambda n: f"{n.prefixes_before} before", lambda n: n.prefixes_received)})
        if back:
            self.cycle_events.append({
                "ts": int(now), "severity": "info", "device": device, "object": "bgp", "kind": "bgp-prefixes-back",
                "detail": "prefixes again from " + names(back, lambda n: n.prefixes_received, lambda n: n.prefixes_event)})

    def parse_uptime(self, uptime_str: str) -> Optional[timedelta]:
        """Parse BGP uptime string to timedelta"""
        try:
            # Handle different uptime formats: "1d23h", "23:45:12", "never"
            if uptime_str.lower() == "never":
                return timedelta(0)
            
            # Formats such as "1y02w", "01w2d22h", or "4m12s".
            if re.search(r'[ywdhms]', uptime_str, re.IGNORECASE):
                total_seconds = 0

                year_match = re.search(r'(\d+)y', uptime_str)
                if year_match:
                    total_seconds += int(year_match.group(1)) * 365 * 24 * 3600
                
                # Extract weeks
                week_match = re.search(r'(\d+)w', uptime_str)
                if week_match:
                    total_seconds += int(week_match.group(1)) * 7 * 24 * 3600
                
                # Extract days
                day_match = re.search(r'(\d+)d', uptime_str)
                if day_match:
                    total_seconds += int(day_match.group(1)) * 24 * 3600
                
                # Extract hours
                hour_match = re.search(r'(\d+)h', uptime_str)
                if hour_match:
                    total_seconds += int(hour_match.group(1)) * 3600
                
                # Extract minutes
                min_match = re.search(r'(\d+)m', uptime_str)
                if min_match:
                    total_seconds += int(min_match.group(1)) * 60

                sec_match = re.search(r'(\d+)s', uptime_str)
                if sec_match:
                    total_seconds += int(sec_match.group(1))
                
                return timedelta(seconds=total_seconds)
            
            # Format: "23:45:12"
            if ':' in uptime_str:
                time_parts = uptime_str.split(':')
                if len(time_parts) == 3:
                    hours = int(time_parts[0])
                    minutes = int(time_parts[1])
                    seconds = int(time_parts[2])
                    return timedelta(hours=hours, minutes=minutes, seconds=seconds)
            
            return None

        except Exception:
            return None

    @staticmethod
    def flap_peer_key(vrf, neighbor_name, interface=None):
        """Session key shared by the text and JSON summary parsers.

        The text summary may render an unnumbered peer as hostname(swp1)
        while the JSON peers map keys the same session by its interface
        name; both collapse to "<vrf>|<interface-or-name>".
        """
        name = interface or neighbor_name
        return "%s|%s" % (vrf or "default", name)

    def _bounded_flap_events(self, events, now=None):
        """Bound one host's flap events without losing counts in the window.

        Within the rolling alert hour only drops from the same sample
        second may be merged. Older history folds by session and hour.
        """
        if len(events) <= self.FLAP_EVENTS_MAX_PER_HOST:
            return events
        cutoff = (float(events[-1]["ts"]) if now is None else now) - 3600
        keep = self.FLAP_EVENTS_MAX_PER_HOST // 2
        folded = {}
        for event in events[:-keep]:
            ts = float(event["ts"])
            bucket_time = ("second", int(ts)) if ts >= cutoff else ("hour", int(ts // 3600))
            key = (event.get("vrf"), event.get("neighbor"), bucket_time,
                   event.get("gap_start") if ts >= cutoff else None)
            bucket = folded.get(key)
            if bucket is None:
                folded[key] = dict(event)
                continue
            bucket["count"] = int(bucket.get("count") or 0) + int(event.get("count") or 0)
            bucket["ts"] = max(bucket["ts"], event["ts"])
            if event.get("estimated"):
                bucket["estimated"] = True
        bounded = sorted(folded.values(), key=lambda event: float(event["ts"]))
        bounded.extend(events[-keep:])
        # A burst across many peers must not discard a live alert.
        active = sum(float(event["ts"]) >= cutoff for event in bounded)
        return bounded[-max(active, self.FLAP_EVENTS_HARD_MAX_PER_HOST):]

    def _bounded_storm_events(self, events, now):
        """Keep recent details plus the peaks needed by the rolling hour.

        A newer equal or higher rate for the same peer outlasts an older
        hit. A lower one can become the peak later, when the older hit
        expires. The active portion is bounded by peer count and the
        minimum storm sampling interval.
        """
        limit = self.FLAP_EVENTS_MAX_PER_HOST
        if len(events) <= limit:
            return events
        peaks = {}
        kept = []
        for index, event in enumerate(reversed(events)):
            keep = index < limit
            if float(event["ts"]) >= now - 3600:
                peer = (event.get("vrf") or "default", event.get("neighbor"))
                try:
                    rate = (float(event["above_quiet"]) if event.get("above_quiet") is not None
                            else float(event["rate"]) - self.STORM_ASSUMED_QUIET_RATE)
                except (TypeError, KeyError, ValueError):
                    rate = 0
                if rate > peaks.get(peer, 0):
                    peaks[peer] = rate
                    keep = True
            if keep:
                kept.append(event)
        kept.reverse()
        return kept

    @classmethod
    def storm_judged_against_assumed_rate(cls, event):
        """Whether an older version recorded this storm against the rate it assumed.

        Such an event has the rate above quiet but not the quiet rate itself,
        and the two are STORM_ASSUMED_QUIET_RATE apart. It says that a session
        received more than a 3 s timer's keepalives, not that it received
        more than it usually does, so it is forgotten when the history loads.
        A session whose own lowest rate was exactly that value is taken for
        one of them: its storms of the last day are lost once.
        """
        if not isinstance(event, dict) or "quiet" in event:
            return False
        try:
            rate = float(event["rate"])
            above_quiet = float(event["above_quiet"])
        except (KeyError, TypeError, ValueError):
            return False
        return abs(rate - above_quiet - cls.STORM_ASSUMED_QUIET_RATE) < 0.15

    def flap_severity(self, count):
        """Map a flap count to critical/warning per thresholds, else None."""
        return bgp_thresholds.grade(self.thresholds, "bgp_flaps", count)

    def storm_severity(self, rate_per_min):
        """Map an update inflow rate to critical/warning per thresholds."""
        return bgp_thresholds.grade(self.thresholds, "bgp_update_storm", rate_per_min)

    def _flap_peer_record(self, peer):
        """Session facts for flap detection from one JSON peer entry."""
        state = str(peer.get("state") or "").strip().lower()
        if state == "noneg":        # since 5.16.1: the session is up, without this address family
            state = "established"
        uptime_seconds = None
        uptime_msec = peer.get("peerUptimeMsec")
        if isinstance(uptime_msec, (int, float)) and not isinstance(uptime_msec, bool):
            uptime_seconds = float(uptime_msec) / 1000.0
        else:
            parsed = self.parse_uptime(str(peer.get("peerUptime") or ""))
            if parsed is not None:
                uptime_seconds = parsed.total_seconds()

        def counter(name):
            value = peer.get(name)
            if isinstance(value, bool) or not isinstance(value, int):
                return None
            return value if value >= 0 else None

        return {
            "state": state,
            "admin_down": (
                "admin" in state or "shut" in state
                or bool(peer.get("adminShutDown"))
            ),
            "uptime_never": (
                str(peer.get("peerUptime") or "").strip().lower() == "never"
            ),
            "uptime_seconds": uptime_seconds,
            # FRR versions differ: the connection counters are OPTIONAL.
            "dropped": counter("connectionsDropped"),
            "established": counter("connectionsEstablished"),
            "msg_rcvd": counter("msgRcvd"),
        }

    @staticmethod
    def _merge_flap_peer_records(target, other):
        """Merge the same session seen in several address families."""
        if other["state"] == "established":
            target["state"] = other["state"]
        target["admin_down"] = target["admin_down"] or other["admin_down"]
        target["uptime_never"] = target["uptime_never"] and other["uptime_never"]
        for field in ("uptime_seconds", "dropped", "established", "msg_rcvd"):
            if other[field] is not None:
                target[field] = (
                    other[field] if target[field] is None
                    else max(target[field], other[field])
                )

    def parse_bgp_summary_json(self, json_text, *, family_states=None, descriptions=None):
        """Parse ``show bgp vrf all summary json`` into per-session records.

        Returns {"<vrf>|<neighbor>": record} or None when the document is
        unusable.  Peers keyed identically in several address families are
        one session and are merged.
        """
        try:
            data = json.loads(json_text)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        peers_by_key = {}
        complete = True
        # A VRF without neighbors is an empty object. A document of nothing
        # else is an explicit zero, a document without a VRF is not.
        saw_family = bool(data) and all(block == {} for block in data.values())
        for top_key, block in data.items():
            if not isinstance(block, dict):
                continue
            if isinstance(block.get("peers"), dict):
                # Single-VRF form: the top-level keys are address families.
                af_blocks = [(str(block.get("vrfName") or "default"), top_key, block)]
            else:
                # "vrf all" form: VRF name -> address-family blocks.
                af_blocks = [
                    (str(af_block.get("vrfName") or top_key), af, af_block)
                    for af, af_block in block.items()
                    if isinstance(af_block, dict)
                    and isinstance(af_block.get("peers"), dict)
                ]
            for vrf, af, af_block in af_blocks:
                peers = af_block["peers"]
                declared = af_block.get("totalPeers")
                if declared is not None and (
                        type(declared) is not int or declared != len(peers)):
                    complete = False
                if not peers and declared is None:
                    complete = False
                saw_family = True
                for peer_name, peer in peers.items():
                    if not isinstance(peer, dict) or not str(peer.get("state") or "").strip():
                        complete = False
                        continue
                    record = self._flap_peer_record(peer)
                    key = self.flap_peer_key(vrf, str(peer_name))
                    if family_states is not None:
                        family_states[(key, af.lower())] = record["state"]
                    # The text summary cuts a description to 20 characters and
                    # prints the software version of a peer that has none.
                    if descriptions is not None and (peer.get("desc") or peer.get("softwareVersion")):
                        descriptions[key] = str(peer.get("desc") or "N/A")
                    existing = peers_by_key.get(key)
                    if existing is None:
                        peers_by_key[key] = record
                    else:
                        self._merge_flap_peer_records(existing, record)
        # The readable rows still constrain neighbor health. Never use
        # an incomplete inventory to advance counters or retire sessions.
        return peers_by_key if saw_family and complete else None

    _TRAILING_COMMA = re.compile(r",(\s*[}\]])")

    def parse_bgp_neighbor_details(self, text):
        """Parse the neighbor detail of the collector into per-session records.

        The collector sends ``show bgp vrf all neighbors json`` without the
        lines the analyzer does not read, which leaves a comma in front of
        some closing braces. Returns {"<vrf>|<neighbor>": record}, or None
        when the document is unusable.
        """
        if not text or not str(text).strip():
            return None
        try:
            data = json.loads(self._TRAILING_COMMA.sub(r"\1", str(text)))
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict):
            return None

        def is_peer(block):
            return isinstance(block, dict) and any(
                key in block for key in ("bgpState", "remoteAs", "bgpTimerHoldTimeMsecs"))

        def seconds(value):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                return None
            return int(round(value / 1000.0))

        details = {}
        for top_key, block in data.items():
            if is_peer(block):
                # Single-VRF form: the top-level keys are the neighbors
                peers = [("default", str(top_key), block)]
            elif isinstance(block, dict):
                vrf = str(block.get("vrfName") or top_key)
                peers = [(vrf, str(name), peer) for name, peer in block.items() if is_peer(peer)]
            else:
                continue
            for vrf, name, peer in peers:
                reason = peer.get("lastResetDueTo")
                reason = " ".join(str(reason).split())[:160] if isinstance(reason, str) else ""
                notification = peer.get("lastNotificationReason")
                if reason and isinstance(notification, str) and notification.strip():
                    reason = "%s (%s)" % (reason, " ".join(notification.split())[:120])
                peer_host = peer.get("hostname")
                bfd = peer.get("peerBfdInfo")
                changed = bfd.get("bfdLastUpdateEpoch") if isinstance(bfd, dict) else None      # not before FRR 10
                details[self.flap_peer_key(vrf, name)] = {
                    "keepalive": seconds(peer.get("bgpTimerKeepAliveIntervalMsecs")),
                    "hold_time": seconds(peer.get("bgpTimerHoldTimeMsecs")),
                    "configured_keepalive": seconds(peer.get("bgpTimerConfiguredKeepAliveIntervalMsecs")),
                    "configured_hold_time": seconds(peer.get("bgpTimerConfiguredHoldTimeMsecs")),
                    "last_reset": reason or None,
                    "last_reset_age": seconds(peer.get("lastResetTimerMsecs")),
                    "peer_hostname": str(peer_host)[:128] if isinstance(peer_host, str) and peer_host else None,
                    "bfd": isinstance(bfd, dict),
                    "bfd_state": str(bfd.get("status") or "").lower()[:20] or None if isinstance(bfd, dict) else None,
                    "bfd_since": changed if type(changed) is int and changed > 0 else None,
                    "description": str(peer.get("nbrDesc") or ""),
                }
        return details

    @staticmethod
    def reset_age(printed, since, established):
        """Seconds since the last reset, None where the timer does not say it.

        Up to Cumulus Linux 5.14 FRR prints it without the whole days. A
        session that came up ``since`` seconds ago was reset before that, so
        the days that are missing are added; one that is down can have been
        reset again since then.
        """
        if printed is None or since is None or since < 86400 or printed >= since - 60:
            return printed
        if established:
            return printed + 86400 * math.ceil((since - printed) / 86400)
        return printed if printed >= 86400 else None

    def mark_pending_timers(self):
        """Mark the sessions that still run with the timers of an older configuration.

        BGP agrees on the timers when a session comes up: the hold time is
        the lower of the two configured ones. A session that runs with
        another value than its two ends would agree on now was established
        before the configuration changed, and keeps its timers until it is
        reset. The configured hold time of the far end is known when that
        device is in the collection; without it only a hold time above the
        configured one is certain. Returns the number of marked sessions (a
        session has one row per address family).
        """
        configured = {}  # device -> far-end hostname -> configured hold times
        names = {}
        for hostname, stats in self.current_bgp_stats.items():
            names[str(hostname).lower()] = hostname
            for item in (stats.get("neighbors") or []) if isinstance(stats, dict) else []:
                if not isinstance(item, dict):
                    continue
                item["timers_pending"] = False
                far, hold = item.get("peer_hostname"), item.get("configured_hold_time")
                if isinstance(far, str) and isinstance(hold, int):
                    configured.setdefault(hostname, {}).setdefault(far.lower(), set()).add(hold)
        pending = set()
        for hostname, stats in self.current_bgp_stats.items():
            if not isinstance(stats, dict) or stats.get("data_status") not in (None, "current"):
                continue
            for item in stats.get("neighbors") or []:
                if not isinstance(item, dict) or coerce_bgp_state(item.get("state")) != BGPState.ESTABLISHED:
                    continue
                hold, own = item.get("hold_time"), item.get("configured_hold_time")
                if not isinstance(hold, int) or not isinstance(own, int) or not hold or not own:
                    continue
                far = names.get(str(item.get("peer_hostname") or "").lower())
                theirs = configured.get(far, {}).get(str(hostname).lower()) if far is not None else None
                if theirs:
                    # Not what the two ends agree on today
                    item["timers_pending"] = hold not in {min(own, value) for value in theirs}
                else:
                    item["timers_pending"] = hold > own
                if item["timers_pending"]:
                    pending.add((hostname, self.flap_peer_key(
                        item.get("vrf"), str(item.get("neighbor_name") or ""), item.get("interface"))))
        return len(pending)

    def update_bgp_flap_stats(self, hostname, bgp_json_data, now=None, reset_reasons=None,
                              comparisons=None, text_sessions=None, family_states=None,
                              descriptions=None, sample_id=None, reset_ages=None):
        """Detect session flaps for one CURRENT host from the JSON summary.

        Counter path: delta of monotonic connectionsDropped against the
        persisted baseline (negative delta = FRR restart / clear bgp:
        re-baseline, no flap).  Uptime fallback (counters absent): a peer
        Established at both samples whose uptime is shorter than the elapsed
        poll interval reset at least once.  An absent or unparseable JSON
        document (old collector, JSON-only command failure) changes nothing:
        baselines never advance on missing data.  Returns this cycle's flap
        count.
        """
        if not bgp_json_data:
            return 0
        peers = self.parse_bgp_summary_json(bgp_json_data, family_states=family_states,
                                            descriptions=descriptions)
        if peers is None:
            return 0
        if comparisons is not None:
            # A valid, explicitly empty summary is distinct from a failed
            # JSON command, even when neither provides a family state.
            comparisons["json_sessions"] = peers.keys()
            if text_sessions == peers.keys():
                comparisons["inventory"] = text_sessions
        now = time.time() if now is None else now
        baselines = self.flap_baselines.setdefault(hostname, {})
        events = self.flap_events.setdefault(hostname, [])
        cycle_flaps = 0
        storms = []
        for key, record in peers.items():
            vrf, _, neighbor = key.partition("|")
            baseline = baselines.get(key) \
                if isinstance(baselines.get(key), dict) else None
            if record["dropped"] is not None:
                new_baseline = {
                    "dropped": record["dropped"],
                    "established": (
                        record["established"]
                        if record["established"] is not None else 0
                    ),
                    "ts": int(now),
                }
            else:
                # Counterless FRR: keep a was-established flag so the uptime
                # fallback can prove "Established at both samples".
                new_baseline = {
                    "established": 1 if record["state"] == "established" else 0,
                    "ts": int(now),
                }

            flaps = 0
            estimated = False
            try:
                elapsed = now - float((baseline or {}).get("ts", now))
            except (TypeError, ValueError):
                elapsed = 0.0
            skip_events = (
                baseline is None          # first sight: baseline only
                or record["admin_down"]   # admin action, not a flap
                or record["uptime_never"] # never established
            )
            if baseline is not None and comparisons is not None:
                # Read as shut, or as never up since FRR started: there is no
                # session that could drop. Its counters are not compared any
                # more, so an alert about its earlier flaps ends with their
                # hour instead of waiting for a comparison that never comes.
                if record["admin_down"] or record["uptime_never"]:
                    comparisons["flaps"].add(key)
                # A session that is not up receives no updates either.
                if record["state"] and record["state"] != "established":
                    comparisons["storms"].add(key)
            counter_reset = False
            if not skip_events and record["dropped"] is not None:
                if "dropped" in baseline:
                    try:
                        previous_dropped = int(baseline.get("dropped"))
                        previous_established = int(
                            baseline.get("established") or 0
                        )
                    except (TypeError, ValueError):
                        previous_dropped = None
                    if previous_dropped is not None:
                        delta = record["dropped"] - previous_dropped
                        counter_reset = delta < 0 or (
                            record["established"] is not None
                            and record["established"] < previous_established
                        )
                        if not counter_reset:
                            if comparisons is not None:
                                comparisons["flaps"].add(key)
                            flaps = delta
                # else: counters appeared for the first time; baseline only.
            elif not skip_events and "dropped" not in baseline:
                was_established = bool(baseline.get("established"))
                if (
                    record["state"] == "established"
                    and was_established
                    and record["uptime_seconds"] is not None
                    and elapsed > self.FLAP_UPTIME_SKEW_SECONDS
                ):
                    if comparisons is not None:
                        comparisons["flaps"].add(key)
                    if record["uptime_seconds"] < elapsed - self.FLAP_UPTIME_SKEW_SECONDS:
                        flaps = 1
                        estimated = True
                elif (
                    record["state"] and record["state"] != "established"
                    and record["uptime_seconds"] is not None
                    and record["uptime_seconds"] >= elapsed - self.FLAP_UPTIME_SKEW_SECONDS
                    and comparisons is not None
                ):
                    # Down since before the last sample: nothing dropped.
                    comparisons["flaps"].add(key)
            # else: counters vanished against a counter baseline; re-baseline.

            if flaps > 0:
                event = {
                    "ts": int(now),
                    **({"sample_id": sample_id} if sample_id is not None else {}),
                    "vrf": vrf,
                    "neighbor": neighbor,
                    "count": int(flaps),
                }
                if estimated:
                    event["estimated"] = True
                if elapsed > 3600 + self.FLAP_HOUR_SLACK_SECONDS:
                    # The count spans multiple alert windows. Established
                    # uptime bounds the last possible drop. Keep the daily
                    # count, but never assign the whole gap to this hour.
                    event["gap_start"] = now - elapsed
                    uptime = record["uptime_seconds"]
                    outside_hour = (record["state"] == "established"
                                    and uptime is not None and uptime > 3600)
                    if not outside_hour and comparisons is not None:
                        # The delta cannot confirm recovery either.
                        comparisons["flaps"].discard(key)
                events.append(event)
                cycle_flaps += int(flaps)
                recent, _ = self.neighbor_flap_stats(
                    hostname, vrf, neighbor, now=now, window_seconds=3600)
                severity = self.flap_severity(recent) or "info"
                reason = (reset_reasons or {}).get(key)
                # The Timeline has the time FRR gives for the last drop. It
                # stands beside the log lines then, not at the next scan.
                age = self.reset_age((reset_ages or {}).get(key), record["uptime_seconds"],
                                     record["state"] == "established")
                if age is None and record["state"] and record["state"] != "established":
                    age = record["uptime_seconds"]
                self.cycle_events.append({
                    "ts": int(now - age if age is not None and 0 <= age <= elapsed else now),
                    **({"sample_id": sample_id} if sample_id is not None else {}),
                    "severity": severity,
                    "device": hostname,
                    "object": neighbor,
                    "kind": "bgp-session-flap",
                    "detail": "BGP session flap: %s vrf %s %s (%d drop%s)%s%s%s" % (
                        hostname, vrf, neighbor, flaps,
                        "" if flaps == 1 else "s",
                        " [estimated]" if estimated else "",
                        " [across a collection gap]" if "gap_start" in event else "",
                        "; last reset: %s" % reason if reason else ""),
                })

            # Update-storm evaluation: msgRcvd inflow rate against the same
            # baseline.  The msg_rcvd key is optional and self-describing
            # like the counter/counterless modes: a pre-upgrade baseline
            # without it only re-baselines.  Skipped (re-baseline only) on
            # first sight, counter decrease (session reset), a flap this
            # cycle, or an elapsed window too short to rate meaningfully.
            for name in ("storm", "calm", "storm_scans", "storm_rate", "storm_told", "storm_quiet"):
                if (baseline or {}).get(name):
                    new_baseline[name] = baseline[name]
            if record["msg_rcvd"] is not None:
                # Both ends of the rate interval need subsecond precision.
                # Rounding just the baseline lowers exact threshold hits.
                new_baseline["ts"] = now
                new_baseline["msg_rcvd"] = record["msg_rcvd"]
                previous_msg = None
                if baseline is not None and "msg_rcvd" in baseline:
                    try:
                        previous_msg = int(baseline["msg_rcvd"])
                    except (TypeError, ValueError):
                        previous_msg = None
                msg_elapsed = elapsed
                # The lowest rate this session has been measured at since it
                # came up is its quiet rate; a flap or a counter reset starts
                # over. (The msg_quiet of older versions is not read: it could
                # be the rate they assumed, not one the session had shown.)
                quiet = None
                # Only an established session has a quiet rate: one that is
                # down receives nothing, and folding that 0 in made every
                # later keepalive count as an update storm.
                # A new session may already have received more messages
                # than the previous one by the time it is sampled. After
                # an FRR restart even the drop/established counters can
                # be identical to their old values.
                uptime = record["uptime_seconds"]
                restarted = (uptime is not None
                             and uptime < msg_elapsed - self.FLAP_UPTIME_SKEW_SECONDS)
                same_session = (not skip_events and not counter_reset
                                and not restarted
                                and previous_msg is not None and flaps == 0
                                and record["state"] == "established"
                                and record["msg_rcvd"] >= previous_msg)
                if same_session:
                    try:
                        quiet = float(baseline["msg_floor"])
                    except (KeyError, TypeError, ValueError):
                        quiet = None
                if (same_session
                        and msg_elapsed >= self.STORM_MIN_ELAPSED_SECONDS):
                    rate = (record["msg_rcvd"] - previous_msg) \
                        / (msg_elapsed / 60.0)
                    self.cycle_msg_rates.setdefault(hostname, {})[key] = \
                        round(rate, 1)
                    # The first rate measured only sets the quiet rate: there
                    # is nothing of the session's own to hold it against yet.
                    if quiet is not None and comparisons is not None:
                        comparisons["storms"].add(key)
                    quiet = rate if quiet is None else min(quiet, rate)
                    excess = bgp_thresholds.storm_excess(self.thresholds, rate, quiet)
                    usual, seen = self._usual_rate(baseline, quiet)
                    storm_severity = self.storm_severity(excess) if rate >= self.STORM_TIMES_USUAL * usual else None
                    seen = min(seen + 1, self.STORM_USUAL_SCANS)
                    weight = self.STORM_USUAL_SCANS if storm_severity else seen
                    new_baseline["msg_usual"] = [round(usual * (max(rate, 0.1) / usual) ** (1 / weight), 3), seen]
                    if storm_severity is not None:
                        storms.append({
                            "ts": int(now),
                            **({"sample_id": sample_id} if sample_id is not None else {}),
                            "vrf": vrf,
                            "neighbor": neighbor,
                            # The analyzer and notification reader grade
                            # these values again after a history reload.
                            "rate": rate,
                            "above_quiet": excess,
                            "quiet": quiet,
                            "severity": storm_severity,
                        })
                    # The Timeline has where it begins, at the second sample in a row,
                    # where it gets critical and where it ends, at the second quiet
                    # sample. A line for each sample were 1,152 a day for the eight
                    # neighbors of one switch, and the events of all others went for
                    # them. By the second one a switch has been asked as well: on a
                    # morning when every route changes once there is no line
                    # (_forget_busy_sessions).
                    storming = baseline.get("storm")
                    if storm_severity is not None:
                        new_baseline.pop("calm", None)
                        new_baseline.setdefault("storm_quiet", quiet)
                        new_baseline["storm_scans"] = (baseline.get("storm_scans") or 0) + 1 if storming else 1
                        new_baseline["storm_rate"] = round(excess)
                        if not storming or storm_severity == "critical":
                            new_baseline["storm"] = storm_severity
                        if new_baseline["storm_scans"] > 1 and baseline.get("storm_told") != new_baseline["storm"]:
                            new_baseline["storm_told"] = new_baseline["storm"]
                            self.cycle_events.append({
                                "ts": int(now),
                                **({"sample_id": sample_id} if sample_id is not None else {}),
                                "severity": new_baseline["storm"],
                                "device": hostname,
                                "object": neighbor,
                                "session": key,
                                "kind": "bgp-update-storm",
                                "detail": "BGP update storm: %s vrf %s %s "
                                          "(%.1f msgs/min received, %.1f above "
                                          "its quiet rate of %.1f)" % (
                                              hostname, vrf, neighbor, rate,
                                              excess, quiet),
                            })
                    elif storming and quiet > baseline.get("storm_quiet", quiet) and self.storm_severity(
                            bgp_thresholds.storm_excess(self.thresholds, rate, baseline["storm_quiet"])) is not None:
                        # The session dropped in the middle of it and is up again: its first rate is no quiet one
                        new_baseline.pop("calm", None)
                    elif storming and not baseline.get("calm"):
                        new_baseline["calm"] = 1
                    elif storming:
                        for name in ("storm", "calm", "storm_scans", "storm_rate", "storm_told", "storm_quiet"):
                            new_baseline.pop(name, None)
                        if baseline.get("storm_told"):
                            self.cycle_events.append({
                                "ts": int(now),
                                **({"sample_id": sample_id} if sample_id is not None else {}),
                                "severity": "info",
                                "device": hostname,
                                "object": neighbor,
                                "kind": "bgp-updates-quiet",
                                "detail": "BGP update storm over: %s vrf %s %s "
                                          "(%.1f msgs/min received)" % (
                                              hostname, vrf, neighbor, rate),
                            })
                if quiet is not None:
                    new_baseline["msg_floor"] = quiet
                if same_session and "msg_usual" in baseline:
                    new_baseline.setdefault("msg_usual", baseline["msg_usual"])
            baselines[key] = new_baseline

        # Only prune peers absent from both commands. A partial JSON result
        # cannot retire a session still reported by the text summary.
        for key in list(baselines.keys()):
            if key not in peers and (text_sessions is None or key not in text_sessions):
                del baselines[key]

        # Keep the events list bounded within the run as well (the loader
        # applies the same 24h window and per-host cap).
        retention_seconds = self.thresholds["history_retention_hours"] * 3600
        events[:] = [
            event for event in events
            if float(event.get("ts") or 0) >= now - retention_seconds
        ]
        events[:] = self._bounded_flap_events(events, now)
        if not events:
            self.flap_events.pop(hostname, None)

        # Storm hits follow the same sparse window/cap contract.
        if storms:
            self.update_storms.setdefault(hostname, []).extend(storms)
        storm_events = self.update_storms.get(hostname)
        if storm_events is not None:
            storm_events[:] = [
                event for event in storm_events
                if float(event.get("ts") or 0) >= now - retention_seconds
            ]
            storm_events[:] = self._bounded_storm_events(storm_events, now)
            if not storm_events:
                self.update_storms.pop(hostname, None)
        return cycle_flaps

    @staticmethod
    def _usual_rate(baseline, quiet):
        """(the usual rate of a session, how many scans it was learned from); without any the lowest one."""
        try:
            usual, seen = baseline["msg_usual"]
            return max(float(usual), 0.1), int(seen)
        except (KeyError, TypeError, ValueError):
            return max(quiet, 0.1), 0

    def neighbor_flap_stats(self, hostname, vrf, neighbor_name,
                            interface=None, now=None, window_seconds=None):
        """(flaps, any_estimated) for one session from stored events.

        The window is the retained history unless ``window_seconds`` is given.
        """
        now = time.time() if now is None else now
        if window_seconds is None:
            window_seconds = self.thresholds["history_retention_hours"] * 3600
        cutoff = now - window_seconds
        key = self.flap_peer_key(vrf, neighbor_name, interface)
        total = 0
        estimated = False
        for event in self.flap_events.get(hostname) or []:
            if not isinstance(event, dict):
                continue
            try:
                ts = float(event.get("ts") or 0)
                count = int(event.get("count") or 0)
                if window_seconds <= 3600 and "gap_start" in event:
                    continue
            except (TypeError, ValueError):
                continue
            if ts < cutoff or count <= 0:
                continue
            if self.flap_peer_key(
                event.get("vrf"), str(event.get("neighbor") or "")
            ) != key:
                continue
            total += count
            if event.get("estimated"):
                estimated = True
        return total, estimated

    def update_bgp_stats(
        self,
        hostname: str,
        bgp_data: str,
        previous_stats: Optional[Dict[str, Any]] = None,
        bgp_json_data: Optional[str] = None,
        bgp_neighbors_data: Optional[str] = None,
        collection_id: Optional[str] = None,
        captured_ns: Optional[int] = None,
    ):
        """Update BGP statistics for a device"""
        if previous_stats is None:
            previous_stats = self.current_bgp_stats.get(hostname, {})
        prior = previous_stats.get("last_known_stats") or previous_stats
        # Two captures can have the same file time on a coarse filesystem.
        # Compare their contents before substituting the prior session state.
        fingerprint = hashlib.sha256("\0".join((
            bgp_data, bgp_json_data or "", bgp_neighbors_data or ""
        )).encode()).hexdigest()
        same_time = captured_ns is not None and prior.get("captured_ns") == captured_ns
        same_run = collection_id is not None and prior.get("collection_id") == collection_id
        if (same_time or same_run) and prior.get("fingerprint") == fingerprint:
            # Reprocessing a snapshot cannot advance counter baselines,
            # estimate a flap from uptime, or confirm a neighbor retirement.
            self.current_bgp_stats[hostname] = {**prior, "replayed": True}
            return

        neighbors = self.parse_bgp_output(bgp_data)
        current_time = time.time() if captured_ns is None else captured_ns / 1e9

        # Timers and last reset of each session, from the neighbor detail of
        # the same generation. None (old raw file / failed command): the
        # fields stay empty and the page shows no timers for the device.
        neighbor_details = self.parse_bgp_neighbor_details(bgp_neighbors_data) or {}

        # Session-flap detection from the same-generation JSON summary.
        # None (old raw file / JSON-only failure) leaves baselines untouched.
        comparisons = {"flaps": set(), "storms": set()}
        family_states = {}
        descriptions = {}
        sessions = {self.flap_peer_key(n.vrf, n.neighbor_name, n.interface)
                    for n in neighbors}
        revised = same_time or same_run
        sample_id = captured_ns if captured_ns is not None else collection_id
        # Keep just the input counters of the most recent identifiable poll
        # in current stats. No neighbor data or chain in the 50-row history.
        counter_input = None
        if revised:
            counter_input = prior.get("counter_input")
            sample_id = prior.get("counter_sample_id", sample_id)
            json_valid = self.parse_bgp_summary_json(
                bgp_json_data, family_states=family_states, descriptions=descriptions) is not None
        elif sample_id is not None:
            counter_input = self.flap_baselines.get(hostname, {}).copy()
        if revised and (not isinstance(counter_input, dict) or not json_valid):
            # Pre-upgrade state has no previous interval. An invalid read
            # cannot retract a verified event or replace a counter.
            history = self.bgp_history.get(hostname)
            cycle_flap_count = history[-1].get("flap_count", 0) if history else 0
        else:
            if revised:
                self.flap_baselines[hostname] = counter_input.copy()
                for events in (self.flap_events, self.update_storms):
                    if hostname in events:
                        events[hostname] = [event for event in events[hostname]
                                            if event.get("sample_id") != sample_id]
                self.cycle_events[:] = [
                    event for event in self.cycle_events
                    if event.get("device") != hostname or event.get("sample_id") != sample_id]
                self.cycle_msg_rates.pop(hostname, None)
            cycle_flap_count = self.update_bgp_flap_stats(
                hostname, bgp_json_data, now=current_time, comparisons=comparisons,
                sample_id=sample_id,
                text_sessions=sessions,
                family_states=family_states,
                descriptions=descriptions,
                reset_reasons={
                    key: detail["last_reset"] for key, detail in neighbor_details.items()
                    if detail.get("last_reset")
                },
                reset_ages={key: detail["last_reset_age"] for key, detail in neighbor_details.items()},
            )

            json_valid = comparisons.pop("json_sessions", None) is not None
            if revised:
                comparisons.pop("inventory", None)

        # A session disappearing from one command can be a missed read.
        # Require a matching, complete inventory on two consecutive polls
        # before retiring an incident for a session outside that inventory.
        if self.declared_neighbor_total(bgp_data) != len(neighbors):
            comparisons.pop("inventory", None)
        compared_sessions = {
            metric: sorted(key.replace("|", "/", 1) for key in keys & sessions)
            for metric, keys in comparisons.items()
        }
        confirmed = (
            "inventory" in compared_sessions and isinstance(previous_stats, dict)
            and (collection_id is None or previous_stats.get("collection_id") != collection_id)
            and previous_stats.get("data_status", "current") == "current"
            and previous_stats.get("compared_sessions", {}).get("inventory")
            == compared_sessions["inventory"])
        missed = isinstance(previous_stats, dict) and previous_stats.get("data_status") in ("stale", "unknown")
        if (
            isinstance(previous_stats, dict)
            and previous_stats.get("data_status") in ("stale", "unknown")
        ):
            # A stale/unknown placeholder carries neighbors=[] and keeps the
            # real prior stats under last_known_stats; unwrap it so down_since
            # carries over a missed collection instead of re-stamping to now
            # (which would downgrade CRITICAL to WARNING on recovery).
            previous_stats = previous_stats.get("last_known_stats") or {}
        # Flap counters represent a transport session, but neighbor outages
        # belong to a specific address family on it. Do not let an established
        # sibling, or a temporarily shorter summary, close the incident.
        def identity(vrf, peer, interface, family):
            return (self.flap_peer_key(vrf, peer, interface),
                    re.sub(r"\s+", "", family or "unknown").lower())

        # Text and JSON are separate commands. A transition between them
        # cannot prove either outage or recovery for that address family.
        def neighbor_key(n):
            return identity(n.vrf, n.neighbor_name, n.interface, n.address_family)

        observed = {neighbor_key(n): n for n in neighbors}
        missing = observed.keys() ^ family_states.keys() if bgp_json_data else set()
        # Old collectors supply no JSON at all. When JSON was supplied but
        # its totals or rows are inconsistent, even a matching peer list
        # cannot certify an all-clear.
        if bgp_json_data and not json_valid and not missing:
            missing.update(observed)
        conflicts = {
            key: n for key, n in observed.items()
            if key in family_states and
            (n.state == BGPState.ESTABLISHED) != (family_states[key] == "established")
        }
        if conflicts or missing:
            neighbors = [n for n in neighbors if neighbor_key(n) not in conflicts]
            for key in conflicts:
                del observed[key]
            confirmed = False
        inventory_complete = ("inventory" in compared_sessions
                              and observed.keys() == family_states.keys())
        previous_neighbors = {}
        previous_unresolved = []
        if isinstance(previous_stats, dict):
            previous_unresolved = previous_stats.get("unresolved_neighbors", [])
            for item in previous_stats.get("neighbors", []):
                if not isinstance(item, dict):
                    continue
                key = identity(item.get("vrf"), item.get("neighbor_name"),
                               item.get("interface"), item.get("address_family"))
                previous_neighbors[key] = item
        confirmed_removal = (confirmed and inventory_complete and
                             previous_stats.get("neighbor_inventory_complete") and
                             previous_neighbors.keys() == observed.keys())
        for item in previous_unresolved:
            if item.get("conflict_only"):
                continue
            key = identity(item.get("vrf"), item.get("neighbor_name"),
                           item.get("interface"), item.get("address_family"))
            previous_neighbors[key] = item
        # What each session brought, also one that could not be read last time.
        before = {**previous_neighbors, **{
            identity(item.get("vrf"), item.get("neighbor_name"), item.get("interface"), item.get("address_family")): item
            for item in previous_unresolved if item.get("conflict_only")}}
        unresolved = []
        retired = 0
        # A skipped notification cycle must not turn removal into recovery.
        # Keep the identities until they return or a new fault supersedes them.
        removals = {tuple(peer) for peer in previous_stats.get("removed_sessions", [])
                    if isinstance(peer, (list, tuple)) and len(peer) == 2}
        removals.difference_update(observed)
        for key, old in previous_neighbors.items():
            established = coerce_bgp_state(old.get("state")) == BGPState.ESTABLISHED
            if established:
                # Established peers can still be unhealthy. Preserve the
                # exact address family's queue/policy warning over gaps.
                reasons = old.get("neighbor_issues")
                if "neighbor_issues" not in old and previous_stats.get("warning_neighbors"):
                    # Before this field was persisted, only raw counters were saved.
                    try:
                        reasons = [issue for issue in self.established_neighbor_issues(
                            BGPNeighbor(**old)) if issue != "session_flaps"]
                    except (TypeError, ValueError):
                        reasons = []
                if not reasons:
                    continue
                old = {**old, "neighbor_issues": reasons}
            current = observed.get(key)
            if current is None:
                if confirmed_removal:
                    if not established:
                        retired += 1
                    removals.add(key)
                    continue
            elif (current.state != BGPState.ESTABLISHED or
                  (not bgp_json_data or
                   (json_valid and family_states.get(key) == "established"))):
                continue
            unresolved.append(old)
        # Preserve the original down_since or queue warning if there was
        # one. Otherwise record the unverified identity for coverage only.
        unresolved_keys = {identity(item.get("vrf"), item.get("neighbor_name"),
                                    item.get("interface"), item.get("address_family"))
                           for item in unresolved}
        # A peer seen for the first time in just one command has no prior
        # fault to carry over, but still prevents an all-clear.
        for key in sorted((conflicts.keys() | missing) - unresolved_keys):
            vrf, _, peer = key[0].partition("|")
            n = conflicts.get(key) or observed.get(key)
            unresolved.append({
                "vrf": n.vrf if n else vrf,
                "neighbor_name": n.neighbor_name if n else peer,
                "interface": n.interface if n else None,
                "address_family": n.address_family if n else key[1],
                "state": "unknown", "conflict_only": True,
                # What follow_prefixes() and follow_bfd() have to know of it in the next scan
                **{name: before.get(key, {}).get(name) for name in ("prefixes_from", "no_prefixes_since", "prefixes_event",
                                                                    "bfd_state", "bfd_worked", "bfd_with", "bfd_down", "bfd_event")},
                "was_up": self.seen_up(before.get(key, {})),
                "prefixes_before": (before.get(key, {}).get("prefixes_received")
                                    or before.get(key, {}).get("prefixes_before")),
            })
        
        for neighbor in neighbors:
            detail = neighbor_details.get(self.flap_peer_key(neighbor.vrf, neighbor.neighbor_name, neighbor.interface))
            neighbor.peer_hostname = (detail or {}).get("peer_hostname")
            self._note_who_brings(neighbor.__dict__)
        # Set hostname for all neighbors
        for neighbor in neighbors:
            neighbor.hostname = hostname
            session = self.flap_peer_key(
                neighbor.vrf, neighbor.neighbor_name, neighbor.interface)
            detail = neighbor_details.get(session)
            # The summary of FRR 7.5 has no descriptions, the detail has them.
            neighbor.description = (descriptions.get(session) or (detail or {}).get("description")
                                    or neighbor.description)
            if detail:
                for name in ("keepalive", "hold_time", "configured_keepalive",
                             "configured_hold_time", "last_reset", "peer_hostname", "bfd", "bfd_state", "bfd_since"):
                    setattr(neighbor, name, detail[name])
                since = self.parse_uptime(neighbor.uptime)
                age = self.reset_age(detail["last_reset_age"], since.total_seconds() if since is not None else None,
                                     neighbor.state == BGPState.ESTABLISHED)
                if detail["last_reset"] and age is not None:
                    neighbor.last_reset_at = max(0.0, current_time - age)
            self.follow_prefixes(neighbor, before.get(neighbor_key(neighbor), {}), current_time, missed)
            self.follow_bfd(neighbor, before.get(neighbor_key(neighbor), {}), current_time, missed)
            if neighbor.state == BGPState.ESTABLISHED:
                neighbor.down_since = None
                continue
            neighbor.was_up = self.seen_up(before.get(neighbor_key(neighbor), {}))
            neighbor.not_up_yet = self._nobody_there_yet(hostname, neighbor)
            host = str(self.peer_host(neighbor.__dict__) or "").lower().partition(".")[0]
            # FRR forgets the name when it starts again: a server that is off for weeks was critical anew with each upgrade of its leaf
            neighbor.a_host = bool(self.switches and host not in self.switches if host else before.get(neighbor_key(neighbor), {}).get("a_host"))

            parsed_duration = (
                None
                if neighbor.uptime.lower() == "never"
                else self.parse_uptime(neighbor.uptime)
            )
            if parsed_duration is not None:
                neighbor.down_since = max(
                    0.0, current_time - parsed_duration.total_seconds()
                )
                continue

            previous = previous_neighbors.get(identity(
                neighbor.vrf, neighbor.neighbor_name, neighbor.interface,
                neighbor.address_family), {})
            previous_state = coerce_bgp_state(previous.get("state"))
            previous_down_since = previous.get("down_since")
            if (
                previous_state != BGPState.ESTABLISHED
                and previous_state != BGPState.UNKNOWN
                and previous_down_since is not None
            ):
                try:
                    candidate = float(previous_down_since)
                    neighbor.down_since = (
                        candidate if 0 <= candidate <= current_time + 300
                        else current_time
                    )
                except (TypeError, ValueError):
                    neighbor.down_since = current_time
            else:
                neighbor.down_since = current_time
        
        for events in (self._prefix_events, self._bfd_events):
            events(hostname, [(n, before.get(neighbor_key(n), {})) for n in neighbors], current_time)

        # Update current stats (convert enums to strings for JSON serialization)
        neighbor_dicts = []
        for neighbor in neighbors:
            # current_bgp_stats is the non-slim side: give the web export and
            # alerting a cheap per-neighbor 24h flap view.
            neighbor.flaps_24h, neighbor.flaps_estimated = \
                self.neighbor_flap_stats(
                    hostname, neighbor.vrf, neighbor.neighbor_name,
                    neighbor.interface, now=current_time,
                )
            # The flap thresholds are per hour; health is judged on that window.
            neighbor.flaps_1h = self.neighbor_flap_stats(
                hostname, neighbor.vrf, neighbor.neighbor_name,
                neighbor.interface, now=current_time, window_seconds=3600,
            )[0]
            # This cycle's msgRcvd inflow rate (None when not evaluable):
            # row-details display only, never a table column or export field.
            neighbor.msg_rcvd_per_min = self.cycle_msg_rates.get(
                hostname, {}
            ).get(self.flap_peer_key(
                neighbor.vrf, neighbor.neighbor_name, neighbor.interface))
            neighbor_dict = neighbor.__dict__.copy()
            neighbor_dict['state'] = get_enum_value(neighbor.state)
            if neighbor.prefixes_before is None:
                for name in ("prefixes_before", "prefixes_from", "no_prefixes_since", "no_prefixes_look", "no_prefixes", "prefixes_event"):
                    del neighbor_dict[name]
            for name in ("bfd_worked", "bfd_with", "bfd_look", "bfd_down", "bfd_event", "not_spoken", "was_up",
                         "not_up_yet", "shut_there", "a_host"):
                if not neighbor_dict[name]:
                    del neighbor_dict[name]
            if neighbor.state == BGPState.ESTABLISHED:
                neighbor_dict["neighbor_issues"] = [
                    issue for issue in self.established_neighbor_issues(neighbor)
                    if issue != "session_flaps"
                ]
            neighbor_dicts.append(neighbor_dict)

        neighbor_health = [self.assess_neighbor_health(neighbor) for neighbor in neighbors]
        for neighbor_dict, health in zip(neighbor_dicts, neighbor_health):
            # The alerts run some minutes later and would judge the time by themselves
            if neighbor_dict["state"] == BGPState.ESTABLISHED.value:
                del neighbor_dict["health"]
            else:
                neighbor_dict["health"] = health.value
        warning_neighbors = sum(
            health in {BGPHealth.WARNING, BGPHealth.UNKNOWN}
            for health in neighbor_health
        )
        critical_neighbors = sum(
            health == BGPHealth.CRITICAL for health in neighbor_health
        )
        waiting = sum(health == BGPHealth.WAITING for health in neighbor_health)

        # Session-flap alerts have their own severity. Keep queue/policy
        # warnings on the same peer and all down peers in the neighbor alert.
        # Only established peers whose sole issue is flapping are exempt.
        flap_only_warnings = sum(
            neighbor.state == BGPState.ESTABLISHED
            and health == BGPHealth.WARNING
            and self.established_neighbor_issues(neighbor) == ["session_flaps"]
            for neighbor, health in zip(neighbors, neighbor_health)
        )
        # Text status can be current while the independent JSON request
        # failed or only established new baselines. Recovery needs a real
        # comparison for each session, separately for drops and message rate.
        self.current_bgp_stats[hostname] = {
            "flaps_compared": bool(sessions) and sessions <= comparisons["flaps"],
            "storms_compared": bool(sessions) and sessions <= comparisons["storms"],
            # Sessions whose drops / message rate this poll could tell. One
            # that is still unknown must not block the others.
            "compared_sessions": compared_sessions,
            "collection_id": collection_id,
            "captured_ns": captured_ns,
            "fingerprint": fingerprint,
            "counter_input": counter_input,
            "counter_sample_id": sample_id,
            "inventory_confirmed": confirmed,
            "neighbor_inventory_complete": inventory_complete,
            # {neighbor: when it was first missing} of those that somebody took out of the configuration, for as long as the
            # logs name them: bgpd writes "Neighbor deleted" of them, and of each host of a "listen range" that reboots
            "local_as": (re.findall(r"local AS number (\d+)", bgp_data) or [None])[0],
            "configured_before": {
                **{name: at for name, at in ((previous_stats or {}).get("configured_before") or {}).items() if current_time - at < 14400},
                **{item["neighbor_name"]: int(current_time) for item in (previous_stats or {}).get("neighbors") or ()
                   if isinstance(item, dict) and item.get("dynamic") is False and identity(
                       item.get("vrf"), item.get("neighbor_name"), item.get("interface"), item.get("address_family")) not in observed}},
            "unresolved_neighbors": unresolved,
            "retired_down_neighbors": retired,
            "removed_sessions": ([] if critical_neighbors or warning_neighbors or unresolved
                                 else sorted(removals)),
            "flap_only_warnings": flap_only_warnings,
            "neighbors": neighbor_dicts,
            "total_neighbors": len(neighbors),
            "established_neighbors": len([n for n in neighbors if n.state == BGPState.ESTABLISHED]),
            "down_neighbors": len([n for n in neighbors if n.state != BGPState.ESTABLISHED]) - waiting,
            # Never up, and nobody at the other end yet
            "waiting_neighbors": waiting,
            "warning_neighbors": warning_neighbors,
            "critical_neighbors": critical_neighbors,
            "last_update": datetime.now(timezone.utc).isoformat()
        }
        
        # Add to history (keep last 50 entries per device)
        if hostname not in self.bgp_history:
            self.bgp_history[hostname] = []
        
        # Counters only: full neighbor dicts live solely in current_bgp_stats.
        # Embedding them per snapshot grew the fabric-wide history file to GB
        # scale (devices x 50 entries x full neighbor lists) and OOM-killed
        # the analyzer; every trend consumer only reads these counters.
        history_entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "total_neighbors": len(neighbors),
            "established_count": len([n for n in neighbors if n.state == BGPState.ESTABLISHED]),
            "down_count": len([n for n in neighbors if n.state != BGPState.ESTABLISHED]) - waiting,
            "warning_neighbors": warning_neighbors,
            "critical_neighbors": critical_neighbors,
            "flap_count": int(cycle_flap_count),
        }
        if unresolved:
            # Counters above cover only measured peers. Trend consumers
            # need to distinguish incomplete totals from an actual drop.
            history_entry["unresolved_neighbors"] = len(unresolved)

        # Timeline sidecar: device-level down-count transitions between the
        # previous and current cycle. History keeps counters only (the full
        # neighbor lists were deliberately dropped from snapshots), so the
        # event is device-granular by design.
        previous_entry = self.bgp_history[hostname][-1] \
            if self.bgp_history[hostname] else None
        if isinstance(previous_entry, dict):
            def unmeasured_down(rows):
                return sum(coerce_bgp_state(row.get("state")) != BGPState.ESTABLISHED
                           for row in rows if not row.get("conflict_only"))

            try:
                previous_down = int(previous_entry.get("down_count") or 0) + unmeasured_down(previous_unresolved)
            except (TypeError, ValueError):
                previous_down = 0
            if retired:
                self.cycle_events.append({
                    "ts": int(time.time()), "severity": "info", "device": hostname,
                    "object": "bgp", "kind": "bgp-neighbors-removed",
                    "detail": f"{retired} down neighbors removed from inventory",
                })
                previous_down = max(0, previous_down - retired)
            current_down = history_entry["down_count"] + unmeasured_down(unresolved)
            captured_before = prior.get("captured_ns")

            def changed_at(times, pick):
                """By the uptime of the sessions, if that is after the last sample."""
                known = [moment for moment in times if isinstance(captured_before, int)
                         and captured_before / 1e9 <= moment <= current_time]
                return int(pick(known) if known else time.time())

            def names(up):
                """": spine-02(swp2)", the neighbors that are *up*, or down, and were not before."""
                told = set()
                for n in neighbors:
                    then = previous_neighbors.get(neighbor_key(n))
                    was_up = coerce_bgp_state(then.get("state")) == BGPState.ESTABLISHED if then else not up
                    if (n.state == BGPState.ESTABLISHED) == up != was_up and not n.not_up_yet:
                        told.add(n.neighbor_name)
                listed = sorted(told)
                return (": " + ", ".join(listed[:3]) + (f" (+{len(listed) - 3} more)" if len(listed) > 3 else "")) if listed else ""

            if current_down > previous_down:
                self.cycle_events.append({
                    "ts": changed_at([n.down_since for n in neighbors
                                      if n.state != BGPState.ESTABLISHED and n.down_since], min),
                    "severity": "critical" if critical_neighbors else "warning",
                    "device": hostname,
                    "object": "bgp",
                    "kind": "bgp-neighbors-down",
                    "detail": "down neighbors %d → %d (of %d)" % (
                        previous_down, current_down,
                        history_entry["total_neighbors"]) + names(False),
                })
            elif current_down < previous_down:
                self.cycle_events.append({
                    "ts": changed_at([current_time - up.total_seconds() for up in (
                        self.parse_uptime(n.uptime) for n in neighbors if n.state == BGPState.ESTABLISHED) if up], max),
                    "severity": "info",
                    "device": hostname,
                    "object": "bgp",
                    "kind": "bgp-neighbors-recovered",
                    "detail": "down neighbors %d → %d (of %d)" % (
                        previous_down, current_down,
                        history_entry["total_neighbors"]) + names(True),
                })

        if revised and self.bgp_history[hostname]:
            self.bgp_history[hostname][-1] = history_entry
        else:
            self.bgp_history[hostname].append(history_entry)
        
        # Keep only last 50 entries
        if len(self.bgp_history[hostname]) > 50:
            self.bgp_history[hostname] = self.bgp_history[hostname][-50:]
    
    def parse_evpn_output(self, evpn_data: str) -> EVPNStats:
        """Parse EVPN data output from vtysh commands"""
        stats = EVPNStats(hostname="")
        
        lines = evpn_data.strip().split('\n')
        current_section = None
        route_meta_seen = False
        exact_route_counts = {}
        
        for line in lines:
            line = line.strip()

            exact_count = re.match(
                r"^__NFA_EVPN_ROUTE_COUNT__:(2|3|5):(\d+)$", line
            )
            if exact_count:
                exact_route_counts[exact_count.group(1)] = int(exact_count.group(2))
                continue

            route_meta = re.match(
                r"^__NFA_EVPN_ROUTE_META__:MATCHES=(\d+|UNKNOWN):"
                r"EMITTED=(\d+):CAP=(\d+):TRUNCATED=(YES|NO|UNKNOWN)$",
                line,
                re.IGNORECASE,
            )
            if route_meta:
                route_meta_seen = True
                stats.route_rows_total = (
                    int(route_meta.group(1))
                    if route_meta.group(1).upper() != "UNKNOWN"
                    else None
                )
                stats.route_rows_emitted = int(route_meta.group(2))
                stats.route_cap = int(route_meta.group(3))
                stats.routes_truncated = route_meta.group(4).upper() != "NO"
                stats.route_metadata_status = (
                    "complete" if route_meta.group(4).upper() == "NO" else "partial"
                )
                continue
            
            # Detect section markers
            if "=== EVPN VNI SUMMARY ===" in line:
                current_section = "vni_summary"
                continue
            elif "=== EVPN ROUTE COUNTS ===" in line:
                current_section = "route_counts"
                continue
            elif "=== EVPN TYPE COUNTS ===" in line:
                current_section = "type_counts"
                continue
            
            # Parse VNI summary section
            # Format: VNI        Type VxLAN IF              # MACs   # ARPs   # Remote VTEPs  Tenant VRF      VLAN       BRIDGE
            #         300242     L2   vxlan48               0        0        1               default         0          br_default
            #         2303002    L3   vxlan99               7        7        n/a             compute         3702       br_l3vni
            if current_section == "vni_summary":
                # Match VNI lines (starts with number) - Remote VTEPs can be number or n/a
                vni_match = re.match(r'^(\d+)\s+(L2|L3)\s+(\S+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(\S+)(?:\s+(\d+)\s)?', line)
                if vni_match:
                    vni_type = vni_match.group(2)
                    if vni_type == "L2":
                        stats.l2_vnis += 1
                    else:
                        stats.l3_vnis += 1
                    stats.total_vnis += 1
                    
                    # Parse remote_vteps - handle n/a
                    remote_vteps_str = vni_match.group(6)
                    remote_vteps = int(remote_vteps_str) if remote_vteps_str.isdigit() else 0
                    
                    stats.vni_details.append({
                        'vni': int(vni_match.group(1)),
                        'type': vni_type,
                        'interface': vni_match.group(3),
                        'macs': int(vni_match.group(4)),
                        'arps': int(vni_match.group(5)),
                        'remote_vteps': remote_vteps,
                        'vrf': vni_match.group(7) or 'default',
                        'vlan': int(vni_match.group(8) or 0) or None  # not up to Cumulus 5.10
                    })
            
            # Parse type counts section
            # Routes format: " *> [2]:[0]:[48]:[...]" or " *  [5]:[0]:[...]"
            # Lines start with whitespace, then * or >, then route type [N]:
            if current_section == "type_counts":
                # Count Type-2 (MAC/IP) routes - lines with [2]:
                if '[2]:' in line:
                    stats.type2_routes += 1
                # Count Type-5 (IP prefix) routes - lines with [5]:
                elif '[5]:' in line:
                    stats.type5_routes += 1

        parsed_route_rows = stats.type2_routes + stats.type5_routes
        stats.type3_routes = exact_route_counts.get("3")
        if exact_route_counts:
            if "2" in exact_route_counts:
                stats.type2_routes = exact_route_counts["2"]
            if "5" in exact_route_counts:
                stats.type5_routes = exact_route_counts["5"]
            stats.route_rows_total = stats.type2_routes + stats.type5_routes
            stats.route_rows_emitted = parsed_route_rows
            stats.routes_truncated = not {"2", "5"}.issubset(exact_route_counts)
            stats.route_metadata_status = (
                "complete" if not stats.routes_truncated else "partial-count-markers"
            )
        elif not route_meta_seen:
            stats.route_rows_emitted = parsed_route_rows
            # Legacy collectors cap the combined route sample at 1000 without
            # metadata. Exactly hitting that boundary is therefore incomplete.
            if parsed_route_rows >= 1000:
                stats.route_cap = 1000
                stats.routes_truncated = True
                stats.route_metadata_status = "legacy-cap-inferred"

        return stats
    
    def update_evpn_stats(self, hostname: str, evpn_data: str):
        """Update EVPN statistics for a device"""
        stats = self.parse_evpn_output(evpn_data)
        stats.hostname = hostname
        
        self.current_evpn_stats[hostname] = {
            "total_vnis": stats.total_vnis,
            "l2_vnis": stats.l2_vnis,
            "l3_vnis": stats.l3_vnis,
            "type2_routes": stats.type2_routes,
            "type3_routes": stats.type3_routes,
            "type5_routes": stats.type5_routes,
            "vni_details": stats.vni_details,
            "route_rows_emitted": stats.route_rows_emitted,
            "route_rows_total": stats.route_rows_total,
            "route_cap": stats.route_cap,
            "routes_truncated": stats.routes_truncated,
            "route_metadata_status": stats.route_metadata_status,
            "last_update": datetime.now(timezone.utc).isoformat()
        }
    
    # A VNI that has just lost its remote VTEPs may have them again in the next
    # scan: the switch is starting. As long as a BGP neighbor may be down.
    ISOLATED_GRACE_SECONDS = 300
    OTHERS_NAMED = 4

    def find_isolated_vnis(self, vtep_ips=None):
        """Note the L2 VNIs of a switch that reach no other switch, though others of its fabric carry them.

        A VXLAN interface that is down leaves the BGP sessions and the number of VNIs as they
        are; what the switch has lost are its remote VTEPs. Two fabrics can use one number: the
        others are those that EVPN sessions connect it with. A VNI that never had a remote VTEP
        counts beside a switch behind the same EVPN neighbor that has one now. Switches with one
        VTEP address (*vtep_ips*, an MLAG pair) are no other switch for each other. Without type-3
        routes (BUM traffic by multicast, or switched off) a VNI without hosts has none either.
        Two sites can be connected and exchange nothing but the routes between their networks: the
        other one counts only when the switch has had more remote VTEPs than there are behind the
        neighbors of its own.
        """
        vtep_ips, now = vtep_ips or {}, int(time.time())
        fabric = self._evpn_fabrics()
        carriers, sharing, reaching = {}, {}, set()
        group = {device: frozenset(peers) for device, peers in self.evpn_peers.items()}
        groups = {}
        for device, neighbors in group.items():
            groups.setdefault(fabric.get(device), set()).add(neighbors)
        # {neighbors: those of the same fabric with one of them}, None where that is all of them: then nothing is far
        beside = {}
        for known in groups.values():
            for neighbors in known:
                near = [other for other in known if not other.isdisjoint(neighbors)]
                beside[neighbors] = near if len(near) < len(known) else None
        vteps, count = {}, {}        # {(VNI, neighbors): the VTEPs behind exactly these}, and how many behind one of them

        def reaches_far(vni, device, remote):
            neighbors = group.get(device)
            if neighbors is None or beside[neighbors] is None:
                return neighbors is None
            if (vni, neighbors) not in count:
                count[vni, neighbors] = len(set().union(*(vteps.get((vni, other), ()) for other in beside[neighbors])))
            return remote >= count[vni, neighbors]      # its own is among them

        for device in sorted(self.current_evpn_stats):
            for address in vtep_ips.get(device) or ():
                sharing.setdefault(address, set()).add(device)
            for detail in self.current_evpn_stats[device].get("vni_details", []):
                if detail.get("type") == "L2":
                    carriers.setdefault((detail["vni"], fabric.get(device)), {})[device] = True
                    vteps.setdefault((detail["vni"], group.get(device)), set()).add(min(vtep_ips.get(device) or (device,)))
                    if detail.get("remote_vteps"):
                        reaching.update((detail["vni"], peer) for peer in self.evpn_peers.get(device) or ())
        before, self.isolated_vnis = self.isolated_vnis, {}
        for device in set(self.reached_vnis) | set(before) | set(self.current_evpn_stats):
            if device not in self.current_evpn_stats:
                # Not read this time: what was known of it stays, for a switch of the inventory
                if device in self.current_bgp_stats:
                    if device in before:
                        self.isolated_vnis[device] = before[device]
                else:
                    self.reached_vnis.pop(device, None)
                    self.far_vnis.pop(device, None)
                continue
            stats, was = self.current_evpn_stats[device], before.get(device) or {}
            first_look = device not in self.reached_vnis
            known, reached, isolated = set(self.reached_vnis.get(device) or ()), [], {}
            wide, far = set(self.far_vnis[device]) if device in self.far_vnis else known, []     # 0.1.88 did not note it
            details = {detail["vni"]: detail for detail in stats.get("vni_details", []) if detail.get("type") == "L2"}
            same = {device}.union(*(sharing[address] for address in vtep_ips.get(device) or ()))
            for vni in sorted(details):
                if details[vni].get("remote_vteps"):
                    reached.append(vni)
                    if reaches_far(vni, device, details[vni]["remote_vteps"]):
                        far.append(vni)
                    continue
                if vni in known:
                    reached.append(vni)
                if vni in wide:
                    far.append(vni)
                if stats.get("type3_routes") == 0:
                    continue
                old = was.get(str(vni))
                if device not in fabric:
                    if old:
                        isolated[str(vni)] = old        # none of its sessions was ever read
                    continue
                others = [name for name in carriers[vni, fabric[device]] if name not in same and (vni in wide or group[name] & group[device])]
                if others and (vni in known or any((vni, peer) in reaching for peer in self.evpn_peers[device])):
                    first = old.get("first", now) if old else now
                    isolated[str(vni)] = {
                        "first": first, "since": old.get("since") if old else None if first_look else now,
                        "counts": now - first >= self.ISOLATED_GRACE_SECONDS or bool(old and old.get("counts")),
                        "vlan": details[vni].get("vlan"), "others": others[:self.OTHERS_NAMED], "others_total": len(others)}
            self.reached_vnis[device], self.far_vnis[device] = reached, far
            if isolated:
                self.isolated_vnis[device] = isolated
            counted = lambda items: {vni for vni, item in items.items() if item.get("counts")}
            begun, over = counted(isolated) - counted(was), counted(was) - set(isolated)
            gone = {vni for vni in over if int(vni) not in details}
            since = {vni: isolated[vni]["since"] for vni in begun if isolated[vni]["since"]}    # nobody knows when an old one began
            for when in sorted(set(since.values())):
                self._vni_event(device, when, "critical", "vni-isolated", {"has no remote VTEP any more": [vni for vni in since if since[vni] == when]})
            self._vni_event(device, now, "info", "vni-recovered", {"is no longer isolated": over - gone, "is not on the switch any more": gone})

    def _vni_event(self, device, when, severity, kind, found):
        """One event for {what: VNIs}: a second one of the same kind and moment would take its place."""
        parts = [f"VNI {', '.join(sorted(vnis, key=int)[:5])}" + (f" (+{len(vnis) - 5} more)" if len(vnis) > 5 else "") + f" {what}"
                 for what, vnis in found.items() if vnis]
        if parts:
            self.cycle_events.append({"ts": when, "severity": severity, "device": device, "object": "evpn",
                                      "kind": kind, "detail": "; ".join(parts)})

    def _evpn_fabrics(self):
        """{switch: a name for all that EVPN sessions connect it with, over any number of switches}"""
        return self._connected(self.evpn_peers)

    def _bgp_networks(self):
        """The same for the sessions of any kind between two switches of the inventory; not one without any."""
        return self._connected(self.bgp_peers)

    def _connected(self, kept):
        """{switch: a name for all that the sessions in *kept*, {switch: neighbors}, connect it with}, *kept* brought up to date.

        The neighbors of a switch are kept for the time when none of them answers. A neighbor
        that says leaf01 is leaf01.example.com of the inventory, unless there are two of these.
        """
        hosts = set(self.current_bgp_stats) | set(self.current_evpn_stats)
        names, short = {host.lower(): host for host in hosts}, {}
        for host in sorted(hosts):
            short.setdefault(host.lower().partition(".")[0], []).append(host)
        for host, stats in self.current_bgp_stats.items():
            peers = set()
            for row in stats.get("neighbors") or []:
                if kept is self.evpn_peers and "evpn" not in str(row.get("address_family")).lower():
                    continue
                # A route reflector that does not say its name is known by its address
                address = str(row.get("neighbor_ip") or "")
                peer = str(self.peer_host(row) or (address if re.search(r"[.:]", address) else "")).lower()
                same = short.get(peer.partition(".")[0], [])
                if peer in names or len(same) == 1:
                    peers.add(names.get(peer) or same[0])
                elif peer and not same and kept is self.evpn_peers:
                    peers.add(peer)
            if peers:
                kept[host] = sorted(peers)
        for host in [host for host in kept if host not in hosts]:
            del kept[host]
        root = {}

        def find(name):
            while root.setdefault(name, name) != name:
                name = root[name]
            return name

        for host, peers in kept.items():
            for peer in peers:
                root[find(peer)] = find(host)
        return {host: find(host) for host in kept}

    def isolated_vni_table(self):
        rows = self.isolated_vni_rows()
        if not rows:
            return ""
        names = lambda items, count, shown: html.escape(", ".join(map(str, items[:shown])) + (f" (+{count - shown} more)" if count > shown else ""))
        body = "".join(
            f'<tr data-device="{html.escape(row["device"], quote=True)}" data-vnis="{len(row["vnis"])}"><td>{html.escape(row["device"])}</td><td>{names(row["vnis"], len(row["vnis"]), 10)}</td>'
            f'<td>{names([vlan or "-" for vlan in row["vlans"]], len(row["vlans"]), 10)}</td>'
            f'<td class="bgp-critical">none</td><td>{names(row["others"], row["others_total"], self.OTHERS_NAMED)}</td>'
            f'<td>{local_time(row["since"]) if row["since"] else "before " + local_time(row["first_seen"])}</td></tr>\n'
            for row in rows)
        return (
            f'            <div id="isolated-vnis" data-switches="{len({row["device"] for row in rows})}" style="margin-top: 16px;">\n'
            f'                <h4 class="bgp-critical">VNIs that reach no other switch (<span id="isolated-vnis-count">{sum(len(row["vnis"]) for row in rows)}</span>)</h4>\n'
            '                <p style="font-size: 13px; color: #888; margin: 4px 0 8px;">The switch has no remote VTEP for the VNI, '
            "though others carry it: its hosts are cut off from those behind the other switches. Look at the VXLAN interface "
            "of the switch and at its EVPN sessions.</p>\n"
            '                <table class="evpn-table"><thead><tr><th>Switch</th><th>VNI</th><th>VLAN</th><th>Remote VTEPs</th>'
            f"<th>Also on</th><th>Since</th></tr></thead><tbody>\n{body}</tbody></table>\n            </div>\n")

    def isolated_vni_rows(self):
        """The VNIs of each switch that reach no other switch, those of one time and one set of others in one row"""
        rows = {}
        for device, vnis in sorted(self.isolated_vnis.items()):
            for vni, item in sorted(vnis.items(), key=lambda pair: int(pair[0])):
                if item.get("counts"):
                    row = rows.setdefault((device, item["since"], item["first"], tuple(item["others"]), item["others_total"]), {
                        "device": device, "vnis": [], "vlans": [], "others": item["others"], "others_total": item["others_total"],
                        "since": item["since"], "first_seen": item["first"]})
                    row["vnis"].append(int(vni))
                    row["vlans"].append(item["vlan"])
        return list(rows.values())

    def get_evpn_summary(self) -> Dict[str, Any]:
        """Get network-wide EVPN summary"""
        total_devices = len(self.current_evpn_stats)
        unique_vnis = {}
        for device, stats in self.current_evpn_stats.items():
            for detail in stats.get("vni_details", []):
                key = (detail.get("vni"), detail.get("type"))
                aggregate = unique_vnis.setdefault(
                    key,
                    {
                        **detail,
                        "observers": [],
                        "macs": 0,
                        "arps": 0,
                        "remote_vteps": 0,
                    },
                )
                aggregate["observers"].append(device)
                # Per-device counts are observations, not additive network-wide
                # uniques. Max is deterministic and avoids multiplying replicas.
                for field in ("macs", "arps", "remote_vteps"):
                    aggregate[field] = max(
                        aggregate[field], int(detail.get(field, 0) or 0)
                    )
        total_vnis = len(unique_vnis)
        total_l2_vnis = sum(1 for value in unique_vnis.values() if value.get("type") == "L2")
        total_l3_vnis = sum(1 for value in unique_vnis.values() if value.get("type") == "L3")
        total_type2 = sum(s.get("type2_routes", 0) for s in self.current_evpn_stats.values())
        total_type5 = sum(s.get("type5_routes", 0) for s in self.current_evpn_stats.values())
        truncated_devices = sorted(
            device for device, stats in self.current_evpn_stats.items()
            if stats.get("routes_truncated")
        )
        
        return {
            "total_devices": total_devices,
            "total_vnis": total_vnis,
            "l2_vnis": total_l2_vnis,
            "l3_vnis": total_l3_vnis,
            "type2_routes": total_type2,
            "type5_routes": total_type5,
            "route_observation_semantics": True,
            "route_counts_partial": bool(truncated_devices),
            "truncated_devices": truncated_devices,
            "unique_vni_details": list(unique_vnis.values()),
            "per_device": self.current_evpn_stats,
            "timestamp": datetime.now(timezone.utc).isoformat()
        }

    def open_storms(self):
        """What the summary says of the sessions that two scans in a row have seen flooded, None without one.

        In a storm the same routes change again and again. On a morning when everybody starts to work, or while the
        machines of a server move to another one, many routes change, and each of them once: that is none.

        {"switches": {name: sessions}, "sessions": all of them, "rate": messages a minute above the quiet rate, the most, "severity"}.
        The counters of the neighbors do not say where it comes from: each passes the same number on.
        """
        switches, rates, severities = {}, [], set()
        for host, sessions in self.flap_baselines.items():
            if (self.current_bgp_stats.get(host) or {"data_status": "unknown"}).get("data_status", "current") != "current":
                continue
            flooded = [session for session in sessions.values() if isinstance(session, dict) and session.get("storm") and (session.get("storm_scans") or 0) > 1]
            if flooded:
                switches[host] = len(flooded)
                rates += [session.get("storm_rate") or 0 for session in flooded]
                severities.update(session["storm"] for session in flooded)
        if not switches:
            self.storm_now = {}
        source = self.storm_source() if switches else None
        if (self.storm_seen if self.storm_now is None else self.storm_now).get("once"):
            return None
        return {"switches": dict(sorted(switches.items(), key=lambda item: (-item[1], item[0]))), "sessions": len(rates), "rate": max(rates),
                "severity": "critical" if "critical" in severities else "warning", **({"source": source} if source else {})} if switches else None

    def _last_storm_source(self):
        try:
            with open(f"{self.data_dir}/summary/bgp-summary.json", encoding="utf-8") as handle:
                return (json.load(handle).get("update_storms") or {}).get("source")
        except (OSError, ValueError, AttributeError):
            return None

    def storm_source(self):
        """{"routes": [[network, the switch or AS it comes from]], "count": all that came and went} by the switch that was asked.
        When none was, or nothing moved while it looked that can make a storm, as the scan before had it."""
        if not any('"network"' in text for text in self.storm_changes.values()):
            return self._last_storm_source()
        switches, seen = {}, {}
        for host, stats in self.current_bgp_stats.items():
            number = (stats.get("last_known_stats") or stats).get("local_as")
            if number:
                switches.setdefault(number, []).append(host)
        looks, had = "", {}
        for asked, text in self.storm_changes.items():
            for line in text.splitlines():
                looks = line.split()[1] if line.startswith("LOOKS ") else looks
                value = dict(re.findall(r'"(network|version|peerId|path|hostname)":"?([^",]*)', line))
                if not value.get("network"):
                    continue
                versions, origins = seen.setdefault(value["network"], (set(), Counter()))
                versions.add(value.get("version"))
                had.setdefault(value["network"], {}).update(dict.fromkeys(line.split()[0], value.get("version")))
                number = (value.get("path") or "").split(" ")[-1]
                names = switches.get(number) or []
                # An AS can be that of a pair, or of all leaves; a route without a path is of the switch itself or of an iBGP neighbor
                origins["/".join(sorted(names)) if 0 < len(names) <= 2 else f"AS {number}" + (f" by way of {value['hostname']}" if value.get("hostname") else "") if number else
                        asked if value.get("peerId") in (None, "(unspec)") else value.get("hostname") or value["peerId"]] += 1
        # The one that moves most stands first
        routes = sorted(seen.items(), key=lambda item: (-len(item[1][0]), item[0]))
        if not routes:
            return None
        # Again: one that is another one at each of the four looks, or that the scan before saw as well
        again = len(looks) < 4 or had.keys() & set(self.storm_seen.get("networks") or ()) or any(
            all(states.get(one) != states.get(other) for one, other in zip(looks, looks[1:])) for states in had.values())
        # The looks are a sixth of a minute, and a host that comes up is four messages at the most: its MAC address, alone and with
        # the address of each family, and the one that it takes the place of. More than these routes make are of others that the
        # looks do not show, as of a MAC address that moves back and forth in EVPN: one host that came up meanwhile is not the storm
        rate = max((session.get("storm_rate") or 0 for asked in self.storm_changes for session in (self.flap_baselines.get(asked) or {}).values()
                    if isinstance(session, dict) and session.get("storm")), default=0)
        # Near that line each scan would say something else: what was a storm in the last one is none only well below it
        once = not again and rate * (2 if self.storm_seen.get("once") is False else 1) <= 6 * 4 * (len(had) + 3 * len(had) ** 0.5 + 3)
        self.storm_now = {"networks": sorted(had), "once": once}
        if not again and not once:
            return self._last_storm_source()
        return {"routes": [[network, origins.most_common(1)[0][0]] for network, (_versions, origins) in routes[:3]], "count": len(routes)}

    # bgpd does nothing else while it prints its table: for 100,000 paths that is a second on a fast
    # server and more on a switch, and there are four looks. No border with the table of the Internet.
    STORM_TABLE_PATHS = 50_000

    def _small_table(self, host):
        return sum(int(row.get("prefixes_received") or 0) for row in (self.current_bgp_stats.get(host) or {}).get("neighbors") or ()) <= self.STORM_TABLE_PATHS

    def ask_one_of_a_storm(self):
        """Name one switch of a storm for the next scan, which reads its table some times in a row. Each scan another one: one may not answer."""
        self.open_storms()      # what this scan has seen of them has to be in the history
        if (self.storm_seen if self.storm_now is None else self.storm_now).get("once"):
            self._forget_busy_sessions()
        flooded = sorted(host for host, sessions in self.flap_baselines.items() if any(
            isinstance(session, dict) and session.get("storm") and not session.get("calm") for session in sessions.values())
            and (self.current_bgp_stats.get(host) or {"data_status": "unknown"}).get("data_status", "current") == "current" and self._small_table(host))
        path = f"{self.data_dir}/bgp-storm-asked"
        if flooded:
            _atomic_write(path, flooded[int(time.time() // 600) % len(flooded)] + "\n")
        elif os.path.exists(path):
            os.unlink(path)

    def _forget_busy_sessions(self):
        """Take the samples of sessions whose routes changed once each out of the storms of the day: no page, message or report is to speak of them."""
        told = {(event["device"], event.get("session")) for event in self.cycle_events if event.get("kind") == "bgp-update-storm"}
        for host, sessions in self.flap_baselines.items():
            if (self.current_bgp_stats.get(host) or {"data_status": "unknown"}).get("data_status", "current") != "current":
                continue
            for key, session in sessions.items():
                if not isinstance(session, dict) or not session.get("storm") or session.get("calm"):
                    continue
                # Before the first look at the table nobody could tell
                count = 1 if self.storm_seen.get("once") else session.get("storm_scans") or 1
                of_it = [event for event in self.update_storms.get(host) or () if "%s|%s" % (event.get("vrf"), event.get("neighbor")) == key][-count:]
                if of_it:
                    self.update_storms[host] = [event for event in self.update_storms[host] if not any(event is one for one in of_it)]
                if (host, key) in told:
                    told.remove((host, key))
                    session.pop("storm_told", None)
            if host in self.update_storms and not self.update_storms[host]:
                del self.update_storms[host]
        self.cycle_events[:] = [event for event in self.cycle_events
                                if event.get("kind") != "bgp-update-storm" or (event["device"], event.get("session")) in told]

    def set_collection_coverage(
        self,
        expected_devices,
        current_bgp_devices,
        current_evpn_devices,
    ):
        expected = set(expected_devices)
        current_bgp = set(current_bgp_devices)
        current_evpn = set(current_evpn_devices)
        self.collection_coverage = {
            "expected_devices": len(expected),
            "current_bgp_devices": len(current_bgp),
            "current_evpn_devices": len(current_evpn),
            "unavailable_bgp_devices": sorted(expected - current_bgp),
            "unavailable_evpn_devices": sorted(expected - current_evpn),
        }
    
    def get_bgp_summary(self) -> Dict[str, Any]:
        """Get network-wide BGP summary"""
        total_devices = len(self.current_bgp_stats)
        total_neighbors = sum(stats["total_neighbors"] for stats in self.current_bgp_stats.values())
        total_established = sum(stats["established_neighbors"] for stats in self.current_bgp_stats.values())
        total_down = sum(stats["down_neighbors"] for stats in self.current_bgp_stats.values())
        unresolved = sum(len(stats.get("unresolved_neighbors") or [])
                         for stats in self.current_bgp_stats.values())
        total_warning = sum(
            int(stats.get("warning_neighbors", 0) or 0)
            for stats in self.current_bgp_stats.values()
        )
        total_critical = sum(
            int(stats.get("critical_neighbors", 0) or 0)
            for stats in self.current_bgp_stats.values()
        )
        stale_devices = sum(
            1 for stats in self.current_bgp_stats.values()
            if stats.get("data_status") == "stale"
        )
        unknown_devices = sum(
            1 for stats in self.current_bgp_stats.values()
            if stats.get("data_status") == "unknown"
        )
        # Sum SESSION flap events, not per-neighbor rows: the table renders
        # one row per (vrf, address-family, peer), so a session carrying both
        # ipv4-unicast and l2vpn-evpn would be counted twice through rows.
        flap_cutoff_24h = (
            time.time() - self.thresholds["history_retention_hours"] * 3600
        )
        total_flaps_24h = 0
        for hostname in self.current_bgp_stats:
            for event in self.flap_events.get(hostname) or []:
                if not isinstance(event, dict):
                    continue
                try:
                    ts = float(event.get("ts") or 0)
                    count = int(event.get("count") or 0)
                except (TypeError, ValueError):
                    continue
                if ts >= flap_cutoff_24h and count > 0:
                    total_flaps_24h += count

        # Get problem neighbors
        problem_neighbors = []
        healthy_neighbors = 0
        for hostname, stats in self.current_bgp_stats.items():
            for neighbor_data in stats["neighbors"]:
                # Handle both enum and string state values
                neighbor_dict = neighbor_data.copy()
                neighbor_dict['state'] = coerce_bgp_state(neighbor_dict.get('state'))
                
                neighbor = BGPNeighbor(**neighbor_dict)
                health = self.assess_neighbor_health(neighbor)
                if health == BGPHealth.HEALTHY:
                    healthy_neighbors += 1
                if health in [BGPHealth.CRITICAL, BGPHealth.WARNING, BGPHealth.UNKNOWN]:
                    problem_neighbors.append({
                        "hostname": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "state": get_enum_value(neighbor.state),
                        "health": get_enum_value(health),
                        "uptime": neighbor.uptime
                    })
        
        waiting = sum(int(stats.get("waiting_neighbors", 0) or 0) for stats in self.current_bgp_stats.values())
        measured_ratio = healthy_neighbors / (total_neighbors - waiting) * 100 if total_neighbors > waiting else None
        return {
            "total_devices": total_devices,
            "total_neighbors": total_neighbors,
            "established_neighbors": total_established,
            "down_neighbors": total_down,
            "waiting_neighbors": waiting,
            "warning_neighbors": total_warning,
            "critical_neighbors": total_critical,
            "stale_devices": stale_devices,
            "unknown_devices": unknown_devices,
            "flaps_24h": total_flaps_24h,
            "problem_neighbors": problem_neighbors,
            "unresolved_neighbors": unresolved,
            "measured_health_ratio": measured_ratio,
            "health_ratio": None if unresolved else measured_ratio,
            "collection_coverage": dict(self.collection_coverage),
            "timestamp": datetime.now(timezone.utc).isoformat()
        }
    
    def detect_bgp_anomalies(self) -> List[Dict[str, Any]]:
        """Detect BGP anomalies and problems"""
        anomalies = []
        flap_window_seconds = 3600
        flap_cutoff = time.time() - flap_window_seconds

        for hostname, stats in self.current_bgp_stats.items():
            data_status = stats.get("data_status")
            if data_status in {"stale", "unknown"}:
                anomalies.append({
                    "device": hostname,
                    "neighbor": "collection",
                    "type": "BGP_DATA_UNAVAILABLE",
                    "severity": "warning",
                    "message": f"BGP collection is {data_status}" + (
                        "" if stats.get("last_update") else "; it never succeeded"),
                    "details": {
                        "data_status": data_status,
                        "last_update": stats.get("last_update"),
                        "collection_error": stats.get("collection_error"),
                    },
                    "action": "Check device reachability and rerun BGP collection",
                })

            for neighbor_data in stats["neighbors"]:
                neighbor_dict = neighbor_data.copy()
                neighbor_dict['state'] = coerce_bgp_state(neighbor_dict.get('state'))
                neighbor = BGPNeighbor(**neighbor_dict)
                health = self.assess_neighbor_health(neighbor)

                if neighbor.state == BGPState.UNKNOWN:
                    anomalies.append({
                        "device": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "type": "BGP_STATE_UNKNOWN",
                        "severity": "warning",
                        "message": f"BGP neighbor {neighbor.neighbor_name} has an unrecognized state",
                        "details": {
                            "state": get_enum_value(neighbor.state),
                            "uptime": neighbor.uptime,
                            "asn": neighbor.asn,
                            "interface": neighbor.interface,
                            "vrf": neighbor.vrf,
                            "address_family": neighbor.address_family,
                        },
                        "action": "Verify the FRR summary format and neighbor state",
                    })
                    continue

                if health == BGPHealth.WAITING:
                    continue
                if neighbor.state != BGPState.ESTABLISHED:
                    severity = "critical" if health == BGPHealth.CRITICAL else "warning"
                    anomalies.append({
                        "device": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "type": (
                            "BGP_NEIGHBOR_DOWN"
                            if severity == "critical"
                            else "BGP_NEIGHBOR_TRANSIENT"
                        ),
                        "severity": severity,
                        "message": (
                            f"BGP neighbor {neighbor.neighbor_name} is administratively shut down"
                            if neighbor.admin_down else
                            f"BGP neighbor {neighbor.neighbor_name}: the session is shut down on {neighbor.shut_there}"
                            if neighbor.shut_there else
                            f"BGP neighbor {neighbor.neighbor_name} is in {get_enum_value(neighbor.state).upper()} state"
                        ),
                        "details": {
                            "state": get_enum_value(neighbor.state),
                            "uptime": neighbor.uptime,
                            "asn": neighbor.asn,
                            "interface": neighbor.interface,
                            "vrf": neighbor.vrf,
                            "address_family": neighbor.address_family,
                            "critical_after_minutes": self.thresholds["bgp_down_minutes"],
                        },
                        "action": f"Check connectivity and BGP configuration for {neighbor.neighbor_name}",
                    })
                    continue

                issues = self.established_neighbor_issues(neighbor)
                if "high_queue" in issues:
                    anomalies.append({
                        "device": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "type": "BGP_HIGH_QUEUE",
                        "severity": "warning",
                        "message": f"High queue depth detected: InQ={neighbor.in_queue}, OutQ={neighbor.out_queue}",
                        "details": {
                            "in_queue": neighbor.in_queue,
                            "out_queue": neighbor.out_queue,
                            "state": get_enum_value(neighbor.state)
                        },
                        "action": "Monitor for potential congestion or processing delays"
                    })
                if "low_prefixes" in issues:
                    anomalies.append({
                        "device": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "type": "BGP_LOW_PREFIXES",
                        "severity": "warning",
                        "message": f"Low prefix count: receiving only {neighbor.prefixes_received} prefixes",
                        "details": {
                            "prefixes_received": neighbor.prefixes_received,
                            "prefixes_sent": neighbor.prefixes_sent,
                            "state": get_enum_value(neighbor.state)
                        },
                        "action": "Verify route advertisements and filtering policies"
                    })
                if "no_prefixes" in issues:
                    anomalies.append({
                        "device": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "type": "BGP_NO_PREFIXES",
                        "severity": "warning",
                        "message": f"The session is up, but brings no prefixes any more ({neighbor.prefixes_before} before)",
                        "details": {
                            "prefixes_received": 0,
                            "prefixes_before": neighbor.prefixes_before,
                            "state": get_enum_value(neighbor.state),
                            "uptime": neighbor.uptime,
                            "asn": neighbor.asn,
                            "interface": neighbor.interface,
                            "vrf": neighbor.vrf,
                            "address_family": neighbor.address_family,
                        },
                        "action": "Check the route filters on both ends: route-map, prefix-list, and what the neighbor advertises"
                    })
                if "bfd_down" in issues:
                    anomalies.append({
                        "device": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "type": "BGP_BFD_DOWN",
                        "severity": "warning",
                        "message": "The session is up, but its BFD is down: a dead neighbor is noticed after the hold time"
                                   + (f" of {neighbor.hold_time} seconds only" if neighbor.hold_time else " only"),
                        "details": {
                            "state": get_enum_value(neighbor.state),
                            "uptime": neighbor.uptime,
                            "asn": neighbor.asn,
                            "interface": neighbor.interface,
                            "vrf": neighbor.vrf,
                            "address_family": neighbor.address_family,
                        },
                        "action": "Check what drops the packets of BFD (UDP 3784 and 4784) between the two: an ACL, a firewall, or BFD that is off on the other end"
                    })
                if "message_ratio" in issues:
                    ratio = min(neighbor.messages_sent, neighbor.messages_received) / max(
                        neighbor.messages_sent, neighbor.messages_received
                    )
                    anomalies.append({
                        "device": hostname,
                        "neighbor": neighbor.neighbor_name,
                        "type": "BGP_MESSAGE_RATIO",
                        "severity": "warning",
                        "message": f"Message RX/TX ratio is {ratio:.1%}",
                        "details": {
                            "messages_received": neighbor.messages_received,
                            "messages_sent": neighbor.messages_sent,
                            "state": get_enum_value(neighbor.state),
                        },
                        "action": "Review message flow only if this directional ratio is expected to be balanced",
                    })

            # Session flaps within the alerting window (thresholds are
            # flaps-per-hour; the table's 24h column is display only).
            flap_sessions = {}
            for event in self.flap_events.get(hostname) or []:
                if not isinstance(event, dict):
                    continue
                try:
                    ts = float(event.get("ts") or 0)
                    count = int(event.get("count") or 0)
                except (TypeError, ValueError):
                    continue
                if ts < flap_cutoff or count <= 0 or "gap_start" in event:
                    continue
                session = (
                    str(event.get("vrf") or "default"),
                    str(event.get("neighbor") or "?"),
                )
                entry = flap_sessions.setdefault(
                    session, {"count": 0, "estimated": False}
                )
                entry["count"] += count
                if event.get("estimated"):
                    entry["estimated"] = True
            # A flap names its session by address or interface, the table by name.
            session_states = {}
            for peer in stats["neighbors"]:
                for field in ("neighbor_name", "neighbor_ip", "interface"):
                    if peer.get(field):
                        session_states.setdefault(
                            self.flap_peer_key(peer.get("vrf"), peer[field]), set()
                        ).add(coerce_bgp_state(peer.get("state")))
            for (vrf, neighbor_name) in sorted(flap_sessions):
                entry = flap_sessions[(vrf, neighbor_name)]
                severity = self.flap_severity(entry["count"])
                if severity is None:
                    continue
                anomalies.append({
                    "device": hostname,
                    "neighbor": neighbor_name,
                    "type": "BGP_SESSION_FLAPS",
                    "severity": severity,
                    "message": (
                        f"BGP session flapped {entry['count']} time(s) "
                        "in the last hour"
                        + (" (estimated from uptime regression)"
                           if entry["estimated"] else "")
                    ),
                    "details": {
                        "vrf": vrf,
                        "count": entry["count"],
                        "estimated": entry["estimated"],
                        "window_seconds": flap_window_seconds,
                        "flaps_warning": self.thresholds["bgp_flaps_warning"],
                        "flaps_critical": self.thresholds["bgp_flaps_critical"],
                    },
                    "action": (
                        f"Check link stability and BGP timers for {neighbor_name}"
                        + ("; the session re-established between samples"
                           if session_states.get(self.flap_peer_key(vrf, neighbor_name))
                           == {BGPState.ESTABLISHED} else "")
                    ),
                })

            # Update storms within the same alerting window: a session can
            # stay Established while its peer floods route churn; only the
            # msgRcvd rate makes that visible.
            storm_sessions = {}
            for event in self.update_storms.get(hostname) or []:
                if not isinstance(event, dict):
                    continue
                try:
                    ts = float(event.get("ts") or 0)
                    rate = float(event.get("rate") or 0)
                except (TypeError, ValueError):
                    continue
                if ts < flap_cutoff or rate <= 0:
                    continue
                # Events recorded before the quiet rate was tracked carry
                # only the total rate; judge them against the assumed one.
                try:
                    above_quiet = float(event["above_quiet"])
                except (KeyError, TypeError, ValueError):
                    above_quiet = rate - self.STORM_ASSUMED_QUIET_RATE
                session = (
                    str(event.get("vrf") or "default"),
                    str(event.get("neighbor") or "?"),
                )
                storm_sessions[session] = max(
                    storm_sessions.get(session, (0.0, 0.0)),
                    (above_quiet, rate),
                )
            for (vrf, neighbor_name) in sorted(storm_sessions):
                above_quiet, rate = storm_sessions[(vrf, neighbor_name)]
                severity = self.storm_severity(above_quiet)
                if severity is None:
                    continue
                anomalies.append({
                    "device": hostname,
                    "neighbor": neighbor_name,
                    "type": "BGP_UPDATE_STORM",
                    "severity": severity,
                    "message": (
                        f"BGP update storm: {rate:g} msgs/min received "
                        f"between samples, {above_quiet:g} above the "
                        "session's quiet rate"
                    ),
                    "details": {
                        "vrf": vrf,
                        "rate_per_min": rate,
                        "above_quiet_per_min": above_quiet,
                        "window_seconds": flap_window_seconds,
                        "storm_warning":
                            self.thresholds["bgp_update_storm_warning"],
                        "storm_critical":
                            self.thresholds["bgp_update_storm_critical"],
                    },
                    "action": (
                        f"Check for route churn behind {neighbor_name}; "
                        "sustained UPDATE floods burn CPU and delay convergence"
                    ),
                })

        source = (self.open_storms() or {}).get("source")
        for anomaly in anomalies if source else ():
            if anomaly["type"] == "BGP_UPDATE_STORM":
                anomaly["action"] = bgp_thresholds.source_text(source) + ". " + anomaly["action"]
        return anomalies
    
    def export_bgp_data_for_web(self, output_file: str):
        """Export BGP data for web display"""
        timers_pending_total = self.mark_pending_timers()
        summary = self.get_bgp_summary()
        evpn_summary = self.get_evpn_summary()
        anomalies = self.detect_bgp_anomalies()
        
        # Serialize EVPN per-device data for JavaScript
        evpn_per_device_json = json.dumps(evpn_summary.get('per_device', {})).replace(
            "<", "\\u003c"
        )
        isolated_on = {}
        for row in self.isolated_vni_rows():
            for vni in row["vnis"]:
                isolated_on.setdefault((vni, "L2"), []).append(row["device"])
        evpn_unique_vnis_json = json.dumps([
            {**vni, "isolated": isolated_on.get((vni.get("vni"), vni.get("type")), [])}
            for vni in evpn_summary.get("unique_vni_details", [])
        ]).replace("<", "\\u003c")
        coverage = summary.get("collection_coverage", {})
        expected_devices = int(coverage.get("expected_devices", 0) or 0)
        current_bgp_devices = int(coverage.get("current_bgp_devices", 0) or 0)
        current_evpn_devices = int(coverage.get("current_evpn_devices", 0) or 0)
        if expected_devices and current_bgp_devices == 0:
            coverage_status = "unavailable"
        elif expected_devices and (
            current_bgp_devices < expected_devices
            or current_evpn_devices < expected_devices
        ):
            coverage_status = "partial"
        else:
            coverage_status = "current"

        # Visible stale/partial-coverage banner so a broken or partial
        # collection can never read as a fully-healthy fabric.
        coverage_banner = ""
        if coverage_status == "unavailable":
            coverage_banner = (
                '<div class="coverage-banner coverage-banner-critical">'
                "BGP collection unavailable: no current device data was returned. "
                "The counts below do not reflect live fabric state.</div>"
            )
        elif coverage_status == "partial":
            missing = sorted(
                set(coverage.get("unavailable_bgp_devices", []) or [])
                | set(coverage.get("unavailable_evpn_devices", []) or [])
            )
            missing_detail = ", ".join(missing[:20])
            if len(missing) > 20:
                missing_detail += f" (+{len(missing) - 20} more)"
            coverage_banner = (
                '<div class="coverage-banner">Partial collection: '
                f"{current_bgp_devices}/{expected_devices} BGP and "
                f"{current_evpn_devices}/{expected_devices} EVPN devices reported."
                + (
                    " Not current: " + html.escape(missing_detail)
                    if missing_detail else ""
                )
                + "</div>"
            )
        bgp_coverage_status = coverage_status
        unresolved = summary["unresolved_neighbors"]
        if unresolved:
            if coverage_status == "current":
                bgp_coverage_status = "partial"
            ratio = summary["measured_health_ratio"]
            measured = (f"{ratio:.1f}% of measured neighbors are healthy."
                        if ratio is not None else "No neighbors were measured.")
            coverage_banner += (
                '<div class="coverage-banner" id="unresolved-neighbors">'
                f"Unresolved BGP neighbors: {unresolved}. {measured} "
                "Overall health is unknown until missing or conflicting neighbor states are verified.</div>"
            )
        timers_banner = ""
        if timers_pending_total:
            timers_banner = (
                '<div class="coverage-banner" id="timers-pending-banner">'
                f"{timers_pending_total} session"
                f"{'' if timers_pending_total == 1 else 's'} still run"
                f"{'s' if timers_pending_total == 1 else ''} with the timers of an "
                "older configuration (marked in the Keepalive/Hold column). "
                "BGP agrees on the timers when a session comes up: the "
                "configured ones apply after the session is reset.</div>"
            )
        route_coverage = (
            "partial" if evpn_summary.get("route_counts_partial") else "complete"
        )
        truncated_devices = html.escape(
            ",".join(evpn_summary.get("truncated_devices", [])), quote=True
        )
        health_ratio_display = (
            f"{summary['health_ratio']:.1f}%"
            if summary["health_ratio"] is not None else "N/A"
        )
        problem_neighbors = (
            summary['warning_neighbors'] + summary['critical_neighbors']
        )
        waiting_note = (f'; <span title="Never up, and no link at the port so far: the other end is still to come">'
                        f'{summary["waiting_neighbors"]} not up yet</span>' if summary["waiting_neighbors"] else "")
        if summary['critical_neighbors'] > 0:
            problem_card_class = "card-critical"
            problem_metric_class = "bgp-critical"
        elif summary['warning_neighbors'] > 0:
            problem_card_class = "card-warning"
            problem_metric_class = "bgp-warning"
        else:
            problem_card_class = "card-excellent"
            problem_metric_class = "bgp-excellent"
        flaps_24h_total = int(summary.get('flaps_24h', 0) or 0)
        if flaps_24h_total > 0:
            flaps_card_class = "card-warning"
            flaps_metric_class = "bgp-warning"
        else:
            flaps_card_class = "card-excellent"
            flaps_metric_class = "bgp-excellent"
        # A session appears once per address family in the table.
        session_count = len({
            (hostname, row.get("vrf") or "default",
             row.get("interface") or row.get("neighbor_name"))
            for hostname, stats in self.current_bgp_stats.items()
            for row in stats.get("neighbors") or []
            if isinstance(row, dict)
        })
        
        html_content = f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <script src="/css/theme.js"></script>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>BGP Neighbor Analysis</title>
    <link rel="shortcut icon" href="/png/favicon.ico">
    <link rel="stylesheet" type="text/css" href="/css/select2.min.css">
    <link rel="stylesheet" type="text/css" href="/css/table-filter.css?v=20270101-tf-5">
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            background: #1e1e1e;
            color: #d4d4d4;
            padding: 20px;
            min-height: 100vh;
        }}
        
        /* Page Header */
        .page-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 20px;
            padding-bottom: 15px;
            border-bottom: 1px solid #404040;
        }}
        .page-title {{ font-size: 24px; font-weight: 600; color: #76b900; }}
        .last-updated {{ font-size: 13px; color: #888; }}
        
        /* Dashboard Section */
        .dashboard-section {{
            background: #2d2d2d;
            border-radius: 8px;
            margin-bottom: 20px;
            overflow: hidden;
        }}
        .section-header {{
            padding: 12px 16px;
            background: #333;
            font-weight: 600;
            font-size: 14px;
            color: #76b900;
            display: flex;
            align-items: center;
            gap: 10px;
            border-bottom: 1px solid #404040;
        }}
        .section-content {{ padding: 16px; }}
        .section-content-table {{ padding: 0; overflow-x: auto; }}

        /* Collapsible sections (default collapsed) */
        .collapsible > .section-header {{ cursor: pointer; user-select: none; }}
        .collapsible > .section-header:hover {{ background: #3a3a3a; }}
        .collapsible .collapse-chevron {{ margin-left: auto; flex-shrink: 0; color: #888; transition: transform 0.2s ease; }}
        .collapsible:not(.collapsed) .collapse-chevron {{ transform: rotate(90deg); }}
        .collapsible.collapsed > .section-content {{ display: none; }}

        /* Summary Grid */
        .summary-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(160px, 1fr));
            gap: 12px;
        }}
        .summary-card {{
            background: #252526;
            padding: 15px;
            border-radius: 6px;
            border-left: 3px solid #76b900;
            cursor: pointer;
            transition: all 0.2s ease;
        }}
        .summary-card:hover {{ background: #2d2d2d; transform: translateY(-1px); }}
        .summary-card.active {{ background: #333; border-left-width: 5px; }}
        .evpn-clickable {{ cursor: pointer; }}
        .evpn-clickable:hover {{ box-shadow: 0 2px 8px rgba(0,0,0,0.3); }}
        .card-excellent {{ border-left-color: #76b900; }}
        
        /* EVPN Modal */
        .evpn-modal {{
            display: none;
            position: fixed;
            z-index: 2000;
            left: 0;
            top: 0;
            width: 100%;
            height: 100%;
            background: rgba(0,0,0,0.7);
            backdrop-filter: blur(2px);
        }}
        .evpn-modal.show {{ display: flex; justify-content: center; align-items: center; }}
        .evpn-modal-content {{
            background: #2d2d2d;
            border-radius: 8px;
            width: 90%;
            max-width: 900px;
            max-height: 80vh;
            overflow: hidden;
            box-shadow: 0 4px 20px rgba(0,0,0,0.5);
        }}
        .evpn-modal-header {{
            display: flex;
            justify-content: space-between;
            align-items: center;
            padding: 15px 20px;
            background: #333;
            border-bottom: 1px solid #444;
        }}
        .evpn-modal-header h3 {{ margin: 0; color: #76b900; font-size: 16px; }}
        .evpn-modal-close {{
            background: none;
            border: none;
            color: #888;
            font-size: 24px;
            cursor: pointer;
            padding: 0 5px;
        }}
        .evpn-modal-close:hover {{ color: #fff; }}
        .evpn-modal-body {{
            padding: 0;
            overflow-y: auto;
            max-height: calc(80vh - 60px);
        }}
        .evpn-modal-body table {{
            margin: 0;
        }}
        .evpn-table {{
            width: 100%;
            border-collapse: collapse;
            font-size: 13px;
        }}
        .evpn-table th, .evpn-table td {{
            padding: 10px 12px;
            text-align: left;
            border-bottom: 1px solid #404040;
        }}
        .evpn-table th {{
            background: #333;
            color: #76b900;
            font-weight: 600;
            position: sticky;
            top: 0;
            z-index: 10;
        }}
        .evpn-table tr:hover {{ background: #353535; }}
        .evpn-badge {{
            display: inline-block;
            padding: 2px 8px;
            border-radius: 4px;
            font-size: 11px;
            font-weight: 600;
        }}
        .evpn-badge-l2 {{ background: #9c27b0; color: #fff; }}
        .evpn-badge-l3 {{ background: #ff9800; color: #000; }}
        .card-critical {{ border-left-color: #f44336; }}
        .card-warning {{ border-left-color: #ff9800; }}
        .card-info {{ border-left-color: #4fc3f7; }}
        .metric {{ font-size: 22px; font-weight: bold; color: #d4d4d4; }}
        .metric-label {{ font-size: 12px; color: #888; margin-top: 4px; }}
        .metric-sub {{ font-size: 10px; color: #999; margin-top: 2px; }}
        
        /* BGP Status Colors */
        .bgp-excellent {{ color: #76b900; font-weight: bold; }}
        .bgp-good {{ color: #8bc34a; font-weight: bold; }}
        .bgp-warning {{ color: #ff9800; font-weight: bold; }}
        .bgp-critical {{ color: #f44336; font-weight: bold; }}
        .bgp-unknown {{ color: #888; }}
        .badge {{ display: inline-block; padding: 3px 10px; border-radius: 4px; font-size: 11px; font-weight: 600; text-transform: uppercase; }}
        .badge-green {{ background: rgba(118, 185, 0, 0.2); color: #76b900; }}
        .badge-red {{ background: rgba(244, 67, 54, 0.2); color: #ff6b6b; }}
        .badge-orange {{ background: rgba(255, 152, 0, 0.2); color: #ffb74d; }}
        .badge-gray {{ background: rgba(158, 158, 158, 0.2); color: #999; }}
        .state-established {{ color: #76b900; font-weight: bold; }}
        .state-idle {{ color: #f44336; font-weight: bold; }}
        .state-active {{ color: #f44336; font-weight: bold; }}
        .state-connect {{ color: #f44336; font-weight: bold; }}
        
        /* Table Styling */
        .bgp-table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
        .bgp-table th, .bgp-table td {{ border: 1px solid #404040; padding: 10px 12px; text-align: left; }}
        .bgp-table th {{ background: #333; color: #76b900; font-weight: 600; font-size: 12px; }}
        .bgp-table tbody tr {{ background: #252526; }}
        .bgp-table tbody tr:hover {{ background: #2d2d2d; }}
        
        /* Sortable */
        .sortable {{ cursor: pointer; user-select: none; padding-right: 20px; }}
        .sortable:hover {{ background: #3c3c3c; }}
        .sortable:focus-visible {{ outline: 2px solid #76b900; outline-offset: -2px; }}
        .sort-arrow {{ font-size: 10px; color: #666; margin-left: 5px; opacity: 0.5; }}
        .sort-arrow::before {{ content: '▲▼'; }}
        .sortable.asc .sort-arrow::before {{ content: '▲'; color: #76b900; opacity: 1; }}
        .sortable.desc .sort-arrow::before {{ content: '▼'; color: #76b900; opacity: 1; }}
        .sortable.asc .sort-arrow, .sortable.desc .sort-arrow {{ opacity: 1; }}
        
        /* Filter Info */
        .filter-info {{
            text-align: center;
            padding: 10px 15px;
            margin: 15px 16px;
            background: rgba(118, 185, 0, 0.1);
            border: 1px solid rgba(118, 185, 0, 0.3);
            border-radius: 6px;
            color: #76b900;
            display: none;
            font-size: 13px;
        }}
        .filter-info button {{
            margin-left: 10px;
            padding: 4px 10px;
            background: #76b900;
            color: #000;
            border: none;
            border-radius: 4px;
            cursor: pointer;
            font-size: 12px;
        }}
        
        /* Anomaly Cards */
        .anomaly-card {{
            margin: 10px 0;
            padding: 12px 15px;
            background: #252526;
            border-radius: 6px;
            border-left: 3px solid #f44336;
            cursor: pointer;
            transition: background 0.15s ease;
        }}
        .anomaly-card:hover {{ background: #2f2f30; }}
        .anomaly-card.warning {{ border-left-color: #ff9800; }}
        .anomaly-card h4 {{ color: #d4d4d4; margin-bottom: 8px; font-size: 14px; }}
        .anomaly-card p {{ font-size: 13px; color: #888; margin: 4px 0; }}
        .anomaly-card .anomaly-meta {{ font-size: 12px; color: #9e9e9e; margin: 2px 0 6px; }}
        .anomaly-card .anomaly-shared {{ font-size: 12px; color: #ffb74d; margin-top: 6px; }}
        .sev-badge {{ font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 10px; }}
        .sev-badge.sev-crit {{ background: rgba(244,67,54,0.15); color: #ff8a80; border: 1px solid #7a2a24; }}
        .sev-badge.sev-warn {{ background: rgba(255,152,0,0.15); color: #ffb74d; border: 1px solid #6d511d; }}
        
        /* Buttons */
        .btn {{
            padding: 8px 14px;
            border: none;
            border-radius: 4px;
            font-size: 13px;
            font-weight: 500;
            cursor: pointer;
            transition: all 0.2s;
            display: flex;
            align-items: center;
            gap: 6px;
        }}
        .btn-primary {{ background: linear-gradient(0deg, #76b900 0%, #5a8c00 100%); color: white; }}
        .btn-primary:hover {{ background: linear-gradient(0deg, #8bd400 0%, #6ba000 100%); }}
        .btn-secondary {{ background: linear-gradient(0deg, #4fc3f7 0%, #0288d1 100%); color: white; }}
        .btn-secondary:hover {{ background: linear-gradient(0deg, #81d4fa 0%, #039be5 100%); }}
        .action-buttons {{ display: flex; gap: 10px; align-items: center; }}
        
        /* Device Search - Dark Theme */
        .device-search-container {{ display: flex; align-items: center; gap: 8px; }}
        .device-search-container .select2-container {{ min-width: 200px; }}
        .device-search-container .select2-container--default .select2-selection--single {{
            height: 34px; border: 1px solid #555; border-radius: 4px; background: #3c3c3c; display: flex; align-items: center;
        }}
        .device-search-container .select2-container--default .select2-selection--single .select2-selection__rendered {{
            line-height: 34px; color: #d4d4d4; padding-left: 10px; font-size: 13px;
        }}
        .device-search-container .select2-container--default .select2-selection--single .select2-selection__arrow {{ height: 34px; }}
        .device-search-container .select2-container--default .select2-selection--single .select2-selection__placeholder {{ color: #888; }}
        .select2-dropdown {{ background: #2d2d2d; border: 1px solid #555; }}
        .select2-container--default .select2-search--dropdown .select2-search__field {{ background: #3c3c3c; border: 1px solid #555; color: #d4d4d4; }}
        .select2-container--default .select2-results__option {{ color: #d4d4d4; padding: 8px 12px; }}
        .select2-container--default .select2-results__option--highlighted[aria-selected] {{ background: #76b900; color: #000; }}
        .select2-container--default .select2-results__option[aria-selected=true] {{ background: #3c3c3c; }}
        .clear-search-btn {{ background: #f44336; color: white; border: none; padding: 6px 10px; border-radius: 4px; cursor: pointer; font-size: 12px; display: none; }}
        .clear-search-btn:hover {{ background: #d32f2f; }}
        
        /* Scrollbar */
        ::-webkit-scrollbar {{ width: 8px; height: 8px; }}
        ::-webkit-scrollbar-track {{ background: #1e1e1e; }}
        ::-webkit-scrollbar-thumb {{ background: #404040; border-radius: 4px; }}
        ::-webkit-scrollbar-thumb:hover {{ background: #555; }}
        
        /* Coverage / stale-data banner */
        .coverage-banner {{
            margin: 0 0 20px;
            padding: 10px 14px;
            background: #35270f;
            color: #ffb74d;
            border: 1px solid #6d511d;
            border-radius: 6px;
            font-size: 13px;
        }}
        .coverage-banner-critical {{
            background: #3a1c1c;
            color: #ff8a80;
            border-color: #7d2f2f;
        }}

        /* Empty-state row */
        .empty-row td {{ text-align: center; color: #888; padding: 30px; }}
        tr.rw-hidden {{ display: none !important; }}

        /* Expandable per-row detail panel */
        tbody tr[data-row-id] {{ cursor: pointer; }}
        .detail-row td {{ padding: 0; border-top: 0; }}
        .detail-panel {{ padding: 14px 20px 18px; background: #202020; border-left: 3px solid #76b900; }}
        .detail-title {{ color: #76b900; font-weight: 700; margin-bottom: 12px; font-size: 14px; }}
        .detail-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 6px 24px; }}
        .detail-grid .kv {{ display: grid; grid-template-columns: 150px 1fr; gap: 8px; padding: 5px 0; border-bottom: 1px solid #333; }}
        .detail-grid .kv span:first-child {{ color: #999; }}
        .detail-grid .kv code {{ color: #6fc7df; }}

        @keyframes spin {{ from {{ transform: rotate(0deg); }} to {{ transform: rotate(360deg); }} }}
    </style>
</head>
<body>
    <div data-analysis-summary="bgp" data-collection-status="{bgp_coverage_status}"
         data-unresolved-neighbors="{unresolved}"
         data-expected-devices="{expected_devices}"
         data-current-bgp-devices="{current_bgp_devices}"
         data-current-evpn-devices="{current_evpn_devices}"
         data-warning-neighbors="{summary['warning_neighbors']}"
         data-critical-neighbors="{summary['critical_neighbors']}"
         data-down-neighbors="{summary['down_neighbors']}"
         data-evpn-route-coverage="{route_coverage}"
         data-evpn-truncated-devices="{truncated_devices}" style="display:none">
        <span id="warning-neighbors">{summary['warning_neighbors']}</span>
        <span id="critical-neighbors">{summary['critical_neighbors']}</span>
    </div>
    <!-- Page Header -->
    <div class="page-header">
        <div>
            <div class="page-title">BGP Neighbor Analysis</div>
            <div class="last-updated">Last Updated: {local_time(time.time())}</div>
        </div>
        <div class="action-buttons">
            <div class="device-search-container">
                <select id="deviceSearch" style="width: 200px;">
                    <option value="">Search Device...</option>
                </select>
                <button id="clearSearchBtn" class="clear-search-btn" onclick="clearDeviceSearch()">✕</button>
            </div>
            <button id="thresholds-btn" onclick="openThresholdsModal()" class="btn btn-secondary" title="Thresholds &amp; grading reference">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M3,17V19H9V17H3M3,5V7H13V5H3M13,21V19H21V17H13V15H11V21H13M7,9V11H3V13H7V15H9V9H7M21,13V11H11V13H21M15,9H17V7H21V5H17V3H15V9Z"/></svg>
                Thresholds
            </button>
            <button id="run-analysis" onclick="runAnalysis()" class="btn btn-secondary">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
                    <path d="M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4Z"/>
                </svg>
                Run Analysis
            </button>
            <button id="download-csv" onclick="downloadCSV()" class="btn btn-primary">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
                    <path d="M14,2H6A2,2 0 0,0 4,4V20A2,2 0 0,0 6,22H18A2,2 0 0,0 20,20V8L14,2M18,20H6V4H13V9H18V20Z"/>
                </svg>
                Download CSV
            </button>
        </div>
    </div>
    {coverage_banner}
    {timers_banner}
    <!-- BGP Summary Section -->
    <div class="dashboard-section">
        <div class="section-header">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/>
            </svg>
            BGP Summary
        </div>
        <div class="section-content">
            <div class="summary-grid">
                <div class="summary-card card-info" id="total-devices-card" data-metric-key="bgp_expected_devices" data-metric-value="{summary['total_devices']}">
                    <div class="metric" id="total-devices">{summary['total_devices']}</div>
                    <div class="metric-label">BGP Devices</div>
                </div>
                <div class="summary-card card-info" id="total-neighbors-card" data-metric-key="bgp_total_neighbors" data-metric-value="{summary['total_neighbors']}">
                    <div class="metric" id="total-neighbors">{summary['total_neighbors']}</div>
                    <div class="metric-label">Total Neighbors</div>
                    <div class="metric-sub" title="The table has one row per address family of a session">{session_count} sessions, one row per address family{waiting_note}</div>
                </div>
                <div class="summary-card card-excellent" id="established-card" data-metric-key="bgp_established_neighbors" data-metric-value="{summary['established_neighbors']}">
                    <div class="metric bgp-excellent" id="established-neighbors">{summary['established_neighbors']}</div>
                    <div class="metric-label">Established</div>
                </div>
                <div class="summary-card {problem_card_class}" id="down-card" data-metric-key="bgp_problem_neighbors" data-metric-value="{problem_neighbors}">
                    <div class="metric {problem_metric_class}" id="down-neighbors">{problem_neighbors}</div>
                    <div class="metric-label">Down/Problem</div>
                </div>
                <div class="summary-card {flaps_card_class}" id="flaps-card" data-metric-key="bgp_flaps_24h" data-metric-value="{flaps_24h_total}">
                    <div class="metric {flaps_metric_class}" id="bgp-flaps-24h">{flaps_24h_total}</div>
                    <div class="metric-label">Session Flaps (24h)</div>
                    <div class="metric-sub" title="A flap between two managed switches is recorded by both of them">as seen by each device</div>
                </div>
                <div class="summary-card card-warning" id="stale-devices-card" data-metric-key="bgp_stale_devices" data-metric-value="{summary['stale_devices']}">
                    <div class="metric bgp-warning" id="stale-devices">{summary['stale_devices']}</div>
                    <div class="metric-label">Stale Collections</div>
                </div>
                <div class="summary-card card-info" id="unknown-devices-card" data-metric-key="bgp_unknown_devices" data-metric-value="{summary['unknown_devices']}">
                    <div class="metric bgp-unknown" id="unknown-devices">{summary['unknown_devices']}</div>
                    <div class="metric-label">Unknown Collections</div>
                </div>
                <div class="summary-card" id="health-card" data-metric-key="bgp_health_ratio" data-metric-value="{health_ratio_display}">
                    <div class="metric" id="health-ratio">{health_ratio_display}</div>
                    <div class="metric-label">Health Ratio</div>
                </div>
            </div>
        </div>
    </div>
    
    <!-- EVPN Summary Section -->
    <div class="dashboard-section" id="evpn">
        <div class="section-header">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm-2 15l-5-5 1.41-1.41L10 14.17l7.59-7.59L19 8l-9 9z"/>
            </svg>
            EVPN Summary
        </div>
        <div class="section-content">
            <div class="summary-grid">
                <div class="summary-card card-info evpn-clickable" data-metric-key="evpn_unique_vnis" data-metric-value="{evpn_summary['total_vnis']}" onclick="showEvpnModal('all')" title="Click to see VNI details">
                    <div class="metric" id="evpn-total-vnis" style="color: #4fc3f7;">{evpn_summary['total_vnis']}</div>
                    <div class="metric-label">Unique VNIs</div>
                </div>
                <div class="summary-card evpn-clickable" data-metric-key="evpn_unique_l2_vnis" data-metric-value="{evpn_summary['l2_vnis']}" style="border-left-color: #9c27b0;" onclick="showEvpnModal('L2')" title="Click to see unique L2 VNIs">
                    <div class="metric" id="evpn-l2-vnis" style="color: #ce93d8;">{evpn_summary['l2_vnis']}</div>
                    <div class="metric-label">L2 VNIs</div>
                </div>
                <div class="summary-card evpn-clickable" data-metric-key="evpn_unique_l3_vnis" data-metric-value="{evpn_summary['l3_vnis']}" style="border-left-color: #ff9800;" onclick="showEvpnModal('L3')" title="Click to see unique L3 VNIs">
                    <div class="metric" id="evpn-l3-vnis" style="color: #ffb74d;">{evpn_summary['l3_vnis']}</div>
                    <div class="metric-label">L3 VNIs</div>
                </div>
                <div class="summary-card evpn-clickable" data-metric-key="evpn_type2_route_observations" data-metric-value="{evpn_summary['type2_routes']}" data-route-semantics="per-device-rib-observations-summed" style="border-left-color: #00bcd4;" onclick="showEvpnModal('type2')" title="Per-device RIB observations summed; click for device breakdown">
                    <div class="metric" id="evpn-type2-routes" style="color: #4dd0e1;">{evpn_summary['type2_routes']}</div>
                    <div class="metric-label">Type-2 Routes (MAC/IP)</div>
                </div>
                <div class="summary-card evpn-clickable" data-metric-key="evpn_type5_route_observations" data-metric-value="{evpn_summary['type5_routes']}" data-route-semantics="per-device-rib-observations-summed" style="border-left-color: #8bc34a;" onclick="showEvpnModal('type5')" title="Per-device RIB observations summed; click for device breakdown">
                    <div class="metric" id="evpn-type5-routes" style="color: #aed581;">{evpn_summary['type5_routes']}</div>
                    <div class="metric-label">Type-5 Routes (IP Prefix)</div>
                </div>
            </div>
{self.isolated_vni_table()}        </div>
    </div>
"""
        
        # Collect all neighbors for display
        all_neighbors = []
        
        for hostname, stats in self.current_bgp_stats.items():
            for neighbor_data in stats["neighbors"]:
                # Handle both enum and string state values
                neighbor_dict = neighbor_data.copy()
                neighbor_dict['state'] = coerce_bgp_state(neighbor_dict.get('state'))
                
                neighbor = BGPNeighbor(**neighbor_dict)
                health = self.assess_neighbor_health(neighbor)
                
                neighbor_info = {
                    'hostname': hostname,
                    'neighbor': neighbor,
                    'health': health
                }
                
                all_neighbors.append(neighbor_info)

        neighbor_occurrences = {}
        for item in all_neighbors:
            peer = item["neighbor"]
            identity = (item["hostname"], peer.vrf, peer.neighbor_name)
            neighbor_occurrences[identity] = neighbor_occurrences.get(identity, 0) + 1
        
        # Add anomalies section if any exist
        if anomalies:
            anomalies = sorted(
                anomalies,
                key=lambda a: 0 if str(a.get('severity')) == 'critical' else 1
            )
            critical_count = sum(1 for a in anomalies if str(a.get('severity')) == 'critical')
            warning_count = sum(1 for a in anomalies if str(a.get('severity')) == 'warning')
            severity_badges = ""
            if critical_count:
                severity_badges += f'<span class="sev-badge sev-crit">{critical_count} critical</span>'
            if warning_count:
                severity_badges += f'<span class="sev-badge sev-warn">{warning_count} warning</span>'

            # Cross-device context: the same neighbor failing on several devices.
            neighbor_devices = {}
            for a in anomalies:
                nbr_name = str(a.get('neighbor') or '')
                if nbr_name and nbr_name != 'collection':
                    neighbor_devices.setdefault(nbr_name, set()).add(str(a.get('device')))

            html_content += f"""
    <!-- Issues Section -->
    <div class="dashboard-section collapsible collapsed">
        <div class="section-header" onclick="this.parentElement.classList.toggle('collapsed')" title="Click to expand/collapse">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z"/>
            </svg>
            Detailed Issue Analysis ({len(anomalies)})
            {severity_badges}
            <svg class="collapse-chevron" width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M8.59,16.58L13.17,12L8.59,7.41L10,6L16,12L10,18L8.59,16.58Z"/></svg>
        </div>
        <div class="section-content">
"""
            for anomaly in anomalies:
                severity_class = "warning" if anomaly['severity'] == 'warning' else ""
                anomaly_device_key = html.escape(str(anomaly['device']), quote=True)
                anomaly_device = html.escape(str(anomaly['device']))
                anomaly_neighbor = html.escape(str(anomaly['neighbor']))
                anomaly_message = html.escape(str(anomaly['message']))
                anomaly_action = html.escape(str(anomaly['action']))

                # Compact evidence row from the already-collected details dict.
                details = anomaly.get('details') or {}
                state_txt = str(details.get('state') or '')
                uptime_txt = str(details.get('uptime') or '')
                meta_bits = []
                if details.get('vrf'):
                    meta_bits.append(f"VRF {details['vrf']}")
                address_family = str(details.get('address_family') or '')
                if address_family and address_family != 'unknown':
                    meta_bits.append(address_family)
                if details.get('interface'):
                    meta_bits.append(f"via {details['interface']}")
                if details.get('asn'):
                    meta_bits.append(f"AS {details['asn']}")
                if uptime_txt:
                    if state_txt in ('', 'established'):
                        meta_bits.append(f"uptime {uptime_txt}")
                    elif uptime_txt == 'never':
                        meta_bits.append("never established")
                    else:
                        meta_bits.append(f"down for {uptime_txt}")
                meta_bits = [html.escape(str(bit)) for bit in meta_bits]
                if details.get('last_update'):
                    try:
                        updated = local_time(datetime.fromisoformat(str(details['last_update'])).timestamp())
                    except ValueError:
                        updated = html.escape(str(details['last_update']))
                    meta_bits.append(f"last update {updated}")
                if details.get('collection_error'):
                    meta_bits.append(html.escape(f"error: {details['collection_error']}"))
                meta_html = ""
                if meta_bits:
                    meta_html = (
                        '<p class="anomaly-meta">'
                        + " &middot; ".join(meta_bits)
                        + '</p>'
                    )

                other_devices = sorted(
                    neighbor_devices.get(str(anomaly.get('neighbor') or ''), set())
                    - {str(anomaly.get('device'))}
                )
                shared_html = ""
                if other_devices:
                    shown = ", ".join(html.escape(d) for d in other_devices[:4])
                    if len(other_devices) > 4:
                        shown += f" +{len(other_devices) - 4} more"
                    shared_html = f'<p class="anomaly-shared">Same neighbor also has issues on: {shown}</p>'

                html_content += f"""
            <div class="anomaly-card {severity_class}" data-device-key="{anomaly_device_key}" onclick="filterFromAnomaly(this)" title="Click to show this device in the table below">
                <h4>{anomaly_device} - {anomaly_neighbor}</h4>
                {meta_html}
                <p><strong>Issue:</strong> {anomaly_message}</p>
                <p><strong>Recommended Action:</strong> {anomaly_action}</p>
                {shared_html}
            </div>
"""
            html_content += """
        </div>
    </div>
"""
        
        # BGP neighbors table (sorted by health - problems first)
        html_content += f"""
    <!-- Neighbors Status Section -->
    <div class="dashboard-section">
        <div class="section-header">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                <path d="M4,1H20A1,1 0 0,1 21,2V6A1,1 0 0,1 20,7H4A1,1 0 0,1 3,6V2A1,1 0 0,1 4,1M4,9H20A1,1 0 0,1 21,10V14A1,1 0 0,1 20,15H4A1,1 0 0,1 3,14V10A1,1 0 0,1 4,9M4,17H20A1,1 0 0,1 21,18V22A1,1 0 0,1 20,23H4A1,1 0 0,1 3,22V18A1,1 0 0,1 4,17Z"/>
            </svg>
            BGP Neighbors Status (<span id="table-neighbors">{len(all_neighbors)}</span> total)
        </div>
        <div class="section-content-table">
            <div id="filter-info" class="filter-info">
                <span id="filter-text"></span>
                <button onclick="clearFilter()">Show All</button>
            </div>
            <table class="bgp-table" id="bgp-table" data-row-window="bgp-row">
                <thead>
                <tr>
                    <th class="sortable" data-column="0" data-type="string">Device <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="1" data-type="string">Neighbor <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="2" data-type="port">Interface <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="3" data-type="bgp-state">State <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="4" data-type="number">ASN <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="5" data-type="uptime">Uptime <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="6" data-type="ratio">Prefixes RX/TX <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="7" data-type="ratio">Messages RX/TX <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="8" data-type="ratio">Queue In/Out <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="9" data-type="bgp-health">Health <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="10" data-type="flaps">Flaps (24h) <span class="sort-arrow"></span></th>
                    <th class="sortable" data-column="11" data-type="ratio" title="The keepalive interval and hold time the session runs with, in seconds">Keepalive/Hold <span class="sort-arrow"></span></th>
                </tr>
                </thead>
                <tbody id="bgp-data">
"""
        
        # Add all neighbor data (sorted by health - problems first, then good ones)
        sorted_neighbors = sorted(all_neighbors, key=lambda x: (
            0 if x['health'] == BGPHealth.CRITICAL else
            1 if x['health'] == BGPHealth.WARNING else
            2 if x['health'] == BGPHealth.UNKNOWN else
            3 if x['health'] == BGPHealth.HEALTHY else
            4
        ))

        # Per-row evidence surfaced through an expandable detail panel
        # (description / table_version / down_since / VRF / AF / raw counters).
        row_details = {}

        for row_id, neighbor_info in enumerate(sorted_neighbors):
            neighbor = neighbor_info['neighbor']
            health = neighbor_info['health']
            hostname = neighbor_info['hostname']
            
            state_val = get_enum_value(neighbor.state)
            health_val = get_enum_value(health)
            
            # Badge class based on state
            if state_val == 'established':
                state_badge_class = 'badge badge-green'
            elif health_val == 'critical':
                state_badge_class = 'badge badge-red'
            elif health_val == 'waiting':
                state_badge_class = 'badge badge-gray'
            else:
                state_badge_class = 'badge badge-orange'
            
            health_text = {'waiting': 'NOT UP YET'}.get(health_val, health_val.upper())
            health_title = ("Never up, and no link at the port so far: the other end is still to come" if health_val == 'waiting'
                            else f"Shut down on {neighbor.shut_there}" if neighbor.shut_there and health_val != 'healthy' else "")
            health_title = f' title="{html.escape(health_title, quote=True)}"' if health_title else ""
            # Badge class based on health
            if health_val == 'healthy':
                health_badge_class = 'badge badge-green'
            elif health_val == 'warning':
                health_badge_class = 'badge badge-orange'
            elif health_val == 'critical':
                health_badge_class = 'badge badge-red'
            else:
                health_badge_class = 'badge badge-gray'

            dashboard_state = 'established' if state_val == 'established' else 'down'
            vrf = neighbor.vrf or 'default'
            address_family = neighbor.address_family or 'unknown'
            neighbor_display = (
                neighbor.neighbor_name
                if vrf == 'default'
                else f"{vrf} / {neighbor.neighbor_name}"
            )
            if neighbor_occurrences.get((hostname, vrf, neighbor.neighbor_name), 0) > 1:
                neighbor_display = f"{neighbor_display} [{address_family}]"
            display_hostname = html.escape(str(canonical(hostname)))
            device_key = html.escape(str(hostname), quote=True)
            display_neighbor = html.escape(str(neighbor_display))
            # The device the map can show for this peer (css/map-link.js): the
            # host it reports or is named after. An interface or an address
            # alone names none.
            named_host, has_host, _ = str(neighbor.neighbor_name).partition("(")
            peer_host = html.escape(
                neighbor.peer_hostname or (named_host if has_host else ""), quote=True)
            if has_host:
                # In an element of its own the name gets its display alias, as in
                # the Device column (p2p-alias.js matches whole elements only).
                before, _, after = str(neighbor_display).partition(named_host + "(")
                display_neighbor = "%s<span>%s</span>(%s" % (
                    html.escape(before), html.escape(named_host), html.escape(after))
            # The summary names a peer "host(swp1)" when it is unnumbered and
            # "host(192.0.2.1)" when it is not. Only the first is an interface;
            # the second is the address of the peer.
            peer_address, peer_interface = neighbor.neighbor_ip, neighbor.interface
            try:
                ipaddress.ip_address(str(peer_interface))
            except ValueError:
                pass
            else:
                peer_address, peer_interface = peer_interface, None
            display_interface = html.escape(str(peer_interface or 'N/A'))
            display_vrf = html.escape(str(vrf), quote=True)
            display_address_family = html.escape(str(address_family), quote=True)
            display_uptime = html.escape(str(neighbor.uptime))

            flaps_24h = int(neighbor.flaps_24h or 0)
            flaps_display = f"~{flaps_24h}" if neighbor.flaps_estimated else str(flaps_24h)
            flaps_title = (
                ' title="estimated from uptime regression"'
                if neighbor.flaps_estimated else ''
            )
            # The thresholds are per hour, as in the Health column: four
            # flaps this morning must not sit in red next to HEALTHY. A day's
            # count without a recent flap is history.
            flaps_1h = int(neighbor.flaps_1h or 0)
            if flaps_24h:
                flaps_title = ' title="%d in the last hour%s"' % (
                    flaps_1h,
                    "; estimated from uptime regression"
                    if neighbor.flaps_estimated else "",
                )
            grade = self.flap_severity(flaps_1h)
            if grade == "critical":
                flaps_cell = (
                    f'<span class="badge badge-red"{flaps_title}>{flaps_display}</span>'
                )
            elif grade == "warning":
                flaps_cell = (
                    f'<span class="badge badge-orange"{flaps_title}>{flaps_display}</span>'
                )
            elif flaps_24h:
                flaps_cell = (
                    f'<span class="badge badge-gray"{flaps_title}>{flaps_display}</span>'
                )
            elif neighbor.flaps_estimated:
                flaps_cell = f'<span{flaps_title}>{flaps_display}</span>'
            else:
                flaps_cell = flaps_display

            # The timers the session runs with. Not shown for a session that
            # is down: it has none, and FRR reports the configured ones there.
            def timer_pair(keepalive, hold):
                if isinstance(keepalive, int) and isinstance(hold, int):
                    return f"{keepalive}/{hold}"
                return None

            running_timers = (
                timer_pair(neighbor.keepalive, neighbor.hold_time)
                if state_val == 'established' else None
            )
            configured_timers = timer_pair(
                neighbor.configured_keepalive, neighbor.configured_hold_time)
            if running_timers is None:
                timers_cell = "—"
            elif neighbor.timers_pending:
                timers_cell = (
                    '<span class="badge badge-orange" title="Configured: '
                    f'{html.escape(configured_timers or "n/a", quote=True)}. '
                    'Applies after the session is reset.">'
                    f'{running_timers}</span>'
                )
            else:
                timers_cell = running_timers

            def epoch(value):
                try:
                    return int(float(value))
                except (TypeError, ValueError, OverflowError):
                    return None

            down_since_display = "—"
            if neighbor.down_since:
                try:
                    down_since_display = datetime.fromtimestamp(
                        float(neighbor.down_since)
                    ).strftime("%Y-%m-%d %H:%M:%S")
                except (TypeError, ValueError, OSError, OverflowError):
                    down_since_display = "—"
            row_details[row_id] = {
                "device": str(canonical(hostname)),
                "neighbor": neighbor_display,
                "neighbor_ip": peer_address,
                "vrf": vrf,
                "address_family": address_family,
                "state": state_val.upper(),
                "health": health_val.upper(),
                "description": neighbor.description or "N/A",
                "version": neighbor.version,
                "asn": neighbor.asn,
                "table_version": neighbor.table_version,
                "uptime": neighbor.uptime,
                "down_since": down_since_display,
                # The panel shows the two times on the clock of the viewer.
                "down_since_at": epoch(neighbor.down_since),
                "interface": peer_interface or "N/A",
                "prefixes_received": neighbor.prefixes_received,
                "prefixes_sent": neighbor.prefixes_sent,
                "messages_received": neighbor.messages_received,
                "messages_sent": neighbor.messages_sent,
                "in_queue": neighbor.in_queue,
                "out_queue": neighbor.out_queue,
                "flaps_24h": flaps_display,
                "msg_rate_per_min": (
                    neighbor.msg_rcvd_per_min
                    if isinstance(neighbor.msg_rcvd_per_min, (int, float))
                    else None
                ),
                "timers": running_timers,
                "timers_configured": configured_timers,
                "timers_pending": bool(neighbor.timers_pending and running_timers),
                "last_reset": neighbor.last_reset or None,
                "last_reset_at": epoch(neighbor.last_reset_at),
                "bfd": neighbor.bfd,
                # The session goes on without it: "on" said that a dead neighbor is noticed at once
                "bfd_lost": neighbor.bfd_state if neighbor.state == BGPState.ESTABLISHED and neighbor.bfd_state not in (None, "up") else None,
                "bfd_since": neighbor.bfd_since,
                "prefixes_before": None,
                "no_prefixes_since": epoch(neighbor.no_prefixes_since),
                "prefixes_note": "",
            }
            if neighbor.no_prefixes or neighbor.no_prefixes_look and time.time() - neighbor.no_prefixes_look >= self.SECOND_LOOK_SECONDS:
                row_details[row_id].update(prefixes_before=neighbor.prefixes_before, prefixes_note=(
                    "" if neighbor.no_prefixes else ", no longer counted after a week" if self._long_without_prefixes(neighbor)
                    else f", another neighbor of AS {neighbor.asn} brings some"))
            prefixes_received = neighbor.prefixes_received
            if neighbor.no_prefixes:
                prefixes_received = (f'<span class="badge badge-orange" title="No prefixes any more, '
                                     f'{neighbor.prefixes_before} before">0</span>')

            bfd_badge = ""
            if neighbor.bfd_down:
                bfd_badge = (' <span class="badge badge-orange" title="The session is up without its BFD: a dead neighbor is noticed after the hold time'
                             + (f" of {neighbor.hold_time} seconds only" if neighbor.hold_time else " only") + '">BFD DOWN</span>')

            row_class = "bgp-row" if row_id < ROW_WINDOW else "bgp-row rw-hidden"
            html_content += f"""
        <tr class="{row_class}" data-device-key="{device_key}" data-row-id="{row_id}" onclick="toggleBgpDetails(this, event)" data-health="{health_val}" data-state="{dashboard_state}" data-bgp-state="{state_val}" data-vrf="{display_vrf}" data-address-family="{display_address_family}">
            <td>{display_hostname}</td>
            <td data-map-device="{peer_host}">{display_neighbor}</td>
            <td>{display_interface}</td>
            <td><span class="{state_badge_class}">{state_val.upper()}</span>{bfd_badge}</td>
            <td>{neighbor.asn}</td>
            <td>{display_uptime}</td>
            <td>{prefixes_received}/{neighbor.prefixes_sent}</td>
            <td>{neighbor.messages_received}/{neighbor.messages_sent}</td>
            <td>{neighbor.in_queue}/{neighbor.out_queue}</td>
            <td><span class="{health_badge_class}"{health_title}>{health_text}</span></td>
            <td>{flaps_cell}</td>
            <td>{timers_cell}</td>
        </tr>
"""

        if not sorted_neighbors:
            if coverage_status == "unavailable":
                empty_msg = (
                    "BGP collection is unavailable — no current neighbor "
                    "data was returned."
                )
            elif coverage_status == "partial":
                empty_msg = "No BGP neighbors in the current (partial) collection."
            else:
                empty_msg = (
                    "No BGP neighbors found — every reporting device returned "
                    "an empty neighbor set."
                )
            html_content += (
                f'        <tr class="empty-row"><td colspan="12">{empty_msg}</td></tr>\n'
            )

        html_content += """
                </tbody>
            </table>
        </div>
    </div>

    <!-- Thresholds Section -->
    <div class="dashboard-section">
        <div class="section-header">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor">
                <path d="M12,15.5A3.5,3.5 0 0,1 8.5,12A3.5,3.5 0 0,1 12,8.5A3.5,3.5 0 0,1 15.5,12A3.5,3.5 0 0,1 12,15.5M19.43,12.97C19.47,12.65 19.5,12.33 19.5,12C19.5,11.67 19.47,11.34 19.43,11L21.54,9.37C21.73,9.22 21.78,8.95 21.66,8.73L19.66,5.27C19.54,5.05 19.27,4.96 19.05,5.05L16.56,6.05C16.04,5.66 15.5,5.32 14.87,5.07L14.5,2.42C14.46,2.18 14.25,2 14,2H10C9.75,2 9.54,2.18 9.5,2.42L9.13,5.07C8.5,5.32 7.96,5.66 7.44,6.05L4.95,5.05C4.73,4.96 4.46,5.05 4.34,5.27L2.34,8.73C2.21,8.95 2.27,9.22 2.46,9.37L4.57,11C4.53,11.34 4.5,11.67 4.5,12C4.5,12.33 4.53,12.65 4.57,12.97L2.46,14.63C2.27,14.78 2.21,15.05 2.34,15.27L4.34,18.73C4.46,18.95 4.73,19.03 4.95,18.95L7.44,17.94C7.96,18.34 8.5,18.68 9.13,18.93L9.5,21.58C9.54,21.82 9.75,22 10,22H14C14.25,22 14.46,21.82 14.5,21.58L14.87,18.93C15.5,18.67 16.04,18.34 16.56,17.94L19.05,18.95C19.27,19.03 19.54,18.95 19.66,18.73L21.66,15.27C21.78,15.05 21.73,14.78 21.54,14.63L19.43,12.97Z"/>
            </svg>
            BGP Health Thresholds
        </div>
        <div class="section-content-table">
            <table class="bgp-table">
                <thead>
                    <tr><th>Parameter</th><th>Threshold</th><th>Description</th></tr>
                </thead>
                <tbody>
                    <tr><td>Critical Down Time</td><td>__BGP_DOWN_THRESHOLD__</td><td>Shorter non-established periods remain warnings</td></tr>
                    <tr><td>Not Up Yet</td><td>never up, and no link at its port so far</td><td>A session that waits for its other end is no problem. With a link it is one</td></tr>
                    <tr><td>Shut Down</td><td>at one of the two ends</td><td>A warning at both. Critical for a switch that has no session with another switch left, unless the ones that have shut it go on with the others</td></tr>
                    <tr><td>Neighbor outside the Inventory</td><td>1 day</td><td>A server that speaks BGP, a firewall or a provider: critical on its first day, a warning after that</td></tr>
                    <tr><td>Session Flaps</td><td>__BGP_FLAPS_THRESHOLD__</td><td>Drops of a session in the last hour. One that is up again is a warning in the table</td></tr>
                    <tr><td>Update Storm</td><td>__BGP_STORM_THRESHOLD__</td><td>Updates a minute above the lowest rate of the session, and three times its usual one</td></tr>
                    <tr><td>High Queue Depth</td><td>__BGP_QUEUE_THRESHOLD__</td><td>Processing delays or congestion</td></tr>
                    <tr><td>No Prefixes Any More</td><td>0 in two scans in a row</td><td>An established session that brought some before; until they return, for a week at most</td></tr>
                    <tr><td>BFD Down</td><td>in two scans in a row</td><td>An established session whose BFD worked before, or one between two switches: a dead neighbor is noticed after the hold time only</td></tr>
                    <tr><td>Low Prefix Count</td><td>__BGP_PREFIX_THRESHOLD__</td><td>Disabled by default; policy-specific opt-in</td></tr>
                    <tr><td>Message Ratio</td><td>__BGP_RATIO_THRESHOLD__</td><td>Disabled by default; directional-policy opt-in</td></tr>
                </tbody>
            </table>
        </div>
    </div>

    <!-- EVPN Detail Modal -->
    <div class="evpn-modal" id="evpnModal">
        <div class="evpn-modal-content">
            <div class="evpn-modal-header">
                <h3 id="evpnModalTitle">EVPN Details</h3>
                <button class="evpn-modal-close" onclick="closeEvpnModal()">&times;</button>
            </div>
            <div class="evpn-modal-body" id="evpnModalBody">
                <!-- Content will be populated by JavaScript -->
            </div>
        </div>
    </div>

    <!-- jQuery and Select2 for device search -->
    <script src="/css/jquery-3.5.1.min.js"></script>
    <script src="/css/select2.min.js"></script>
    
    <script>
        // EVPN per-device data
        const evpnPerDevice = __EVPN_DATA_PLACEHOLDER__;
        const evpnUniqueVnis = __EVPN_UNIQUE_VNI_PLACEHOLDER__;
        // Per-neighbor evidence for the expandable detail rows
        const bgpRowDetails = __BGP_ROW_DETAILS_PLACEHOLDER__;

        function escBgp(value) {
            return String(value == null ? '' : value).replace(/[&<>"']/g, c => ({
                '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
            }[c]));
        }

        function kvRow(label, value, mono) {
            const rendered = mono
                ? '<code>' + escBgp(value) + '</code>'
                : escBgp(value);
            return '<div class="kv"><span>' + escBgp(label) + '</span><span>' +
                rendered + '</span></div>';
        }

        // As local-time.js writes the times of the page itself.
        function bgpTime(epoch) {
            return new Date(epoch * 1000).toLocaleString('sv-SE');
        }

        function buildBgpDetailPanel(d) {
            return '<div class="detail-panel">' +
                '<div class="detail-title">' + escBgp(d.device) + ' &#8596; ' +
                escBgp(d.neighbor) + '</div>' +
                '<div class="detail-grid">' +
                kvRow('Neighbor IP', d.neighbor_ip, true) +
                kvRow('Interface', d.interface) +
                kvRow('VRF', d.vrf) +
                kvRow('Address Family', d.address_family) +
                kvRow('State', d.state) +
                kvRow('Health', d.health) +
                kvRow('ASN', d.asn) +
                kvRow('Version', d.version) +
                kvRow('Table Version', d.table_version) +
                kvRow('Uptime', d.uptime) +
                kvRow('Down Since', d.down_since_at ? bgpTime(d.down_since_at) : d.down_since) +
                kvRow('Prefixes RX / TX', d.prefixes_received + ' / ' + d.prefixes_sent +
                    (d.prefixes_before ? ' — none any more since ' + bgpTime(d.no_prefixes_since) + ', ' + d.prefixes_before + ' before' + d.prefixes_note : '')) +
                kvRow('Messages RX / TX', d.messages_received + ' / ' + d.messages_sent) +
                kvRow('Queue In / Out', d.in_queue + ' / ' + d.out_queue) +
                kvRow('Flaps (24h)', d.flaps_24h == null ? '0' : d.flaps_24h) +
                kvRow('Keepalive / Hold (s)', d.timers == null ? 'n/a' : d.timers +
                    (d.timers_pending ? ' — older than the configuration, applies after a session reset' : '')) +
                kvRow('Configured Keepalive / Hold (s)', d.timers_configured == null ? 'n/a' : d.timers_configured) +
                kvRow('Last Reset', d.last_reset == null ? '—' : d.last_reset +
                    (d.last_reset_at ? ' — ' + bgpTime(d.last_reset_at) : '')) +
                kvRow('BFD', d.bfd == null ? 'n/a' : (d.bfd ? 'on' : 'off') + (d.bfd_lost ? ', but ' + d.bfd_lost +
                    (d.bfd_since ? ' since ' + bgpTime(d.bfd_since) : '') + ': a dead neighbor is noticed after the hold time only' : '')) +
                kvRow('Messages RX (msgs/min, keepalives included)', d.msg_rate_per_min == null ? 'n/a' : d.msg_rate_per_min) +
                kvRow('Description', d.description) +
                '</div></div>';
        }

        function clearBgpDetailRows() {
            document.querySelectorAll('#bgp-table tr.detail-row').forEach(r => r.remove());
        }

        function toggleBgpDetails(row, event) {
            if (event && event.target && event.target.closest('a')) return;
            const next = row.nextElementSibling;
            if (next && next.classList.contains('detail-row')) {
                next.remove();
                return;
            }
            clearBgpDetailRows();
            const detail = bgpRowDetails[row.dataset.rowId];
            if (!detail) return;
            const tr = document.createElement('tr');
            tr.className = 'detail-row';
            tr.innerHTML = '<td colspan="12">' + buildBgpDetailPanel(detail) + '</td>';
            row.parentNode.insertBefore(tr, row.nextSibling);
        }

        function evpnSortableHeader(label, column, type) {
            return '<th class="sortable evpn-sortable" data-column="' + column +
                '" data-type="' + type + '" scope="col" tabindex="0" aria-sort="none"' +
                ' title="Sort by ' + label + '">' + label +
                ' <span class="sort-arrow" aria-hidden="true"></span></th>';
        }

        function sortEvpnTable(table, columnIndex, direction, type) {
            const tbody = table.tBodies[0];
            if (!tbody) return;

            const rows = Array.from(tbody.rows).map((row, originalIndex) => ({
                row,
                originalIndex
            }));

            const cellValue = (row) => {
                const cell = row.cells[columnIndex];
                if (!cell) return '';
                return cell.dataset.sortValue !== undefined
                    ? cell.dataset.sortValue
                    : cell.textContent.trim();
            };

            rows.sort((a, b) => {
                const aValue = cellValue(a.row);
                const bValue = cellValue(b.row);
                let result = 0;

                if (type === 'number') {
                    const parseNumber = (value) => {
                        const normalized = String(value).replace(/[^0-9.+-]/g, '');
                        return normalized === '' ? Number.NaN : Number(normalized);
                    };
                    const aNumber = parseNumber(aValue);
                    const bNumber = parseNumber(bValue);

                    if (Number.isNaN(aNumber) && Number.isNaN(bNumber)) result = 0;
                    else if (Number.isNaN(aNumber)) result = Infinity;
                    else if (Number.isNaN(bNumber)) result = -Infinity;
                    else result = aNumber - bNumber;
                } else {
                    result = String(aValue).localeCompare(String(bValue), undefined, {
                        numeric: true,
                        sensitivity: 'base'
                    });
                }

                // A row without a value comes last in both directions
                const directedResult = Number.isFinite(result) && direction === 'desc' ? -result : result;
                return directedResult || a.originalIndex - b.originalIndex;
            });

            const fragment = document.createDocumentFragment();
            rows.forEach(item => fragment.appendChild(item.row));
            tbody.appendChild(fragment);
        }

        function initEvpnTableSorting() {
            const table = document.querySelector('#evpnModalBody .evpn-table');
            if (!table) return;

            const headers = Array.from(table.querySelectorAll('th.evpn-sortable'));
            const sortState = { column: -1, direction: 'asc' };

            const activateSort = (header) => {
                const column = Number(header.dataset.column);
                const type = header.dataset.type || 'string';

                if (sortState.column === column) {
                    sortState.direction = sortState.direction === 'asc' ? 'desc' : 'asc';
                } else {
                    sortState.column = column;
                    sortState.direction = 'asc';
                }

                headers.forEach(item => {
                    item.classList.remove('asc', 'desc');
                    item.setAttribute('aria-sort', 'none');
                });
                header.classList.add(sortState.direction);
                header.setAttribute(
                    'aria-sort',
                    sortState.direction === 'asc' ? 'ascending' : 'descending'
                );
                sortEvpnTable(table, column, sortState.direction, type);
            };

            headers.forEach(header => {
                header.addEventListener('click', () => activateSort(header));
                header.addEventListener('keydown', event => {
                    if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        activateSort(header);
                    }
                });
            });
        }
        
        // EVPN Modal functions
        function showEvpnModal(filterType) {
            const modal = document.getElementById('evpnModal');
            const title = document.getElementById('evpnModalTitle');
            const body = document.getElementById('evpnModalBody');
            
            let html = '';
            
            if (filterType === 'type2' || filterType === 'type5') {
                // Show per-device route count breakdown
                const routeType = filterType === 'type2' ? 'Type-2 Routes (MAC/IP)' : 'Type-5 Routes (IP Prefix)';
                const routeKey = filterType === 'type2' ? 'type2_routes' : 'type5_routes';
                title.textContent = routeType + ' - Per Device';
                
                html = '<table class="evpn-table"><thead><tr>' +
                    evpnSortableHeader('Device', 0, 'string') +
                    evpnSortableHeader('Route Count', 1, 'number') +
                    '</tr></thead><tbody>';
                
                // Sort by route count descending
                const sorted = Object.entries(evpnPerDevice)
                    .map(([device, data]) => ({ device, count: data[routeKey] || 0 }))
                    .filter(d => d.count > 0)
                    .sort((a, b) => b.count - a.count);
                
                sorted.forEach(item => {
                    html += '<tr><td>' + item.device + '</td><td data-sort-value="' +
                        item.count + '">' + item.count.toLocaleString() + '</td></tr>';
                });
                
                html += '</tbody></table>';
                if (sorted.length === 0) html = '<p style="color:#888;text-align:center;">No routes found</p>';
                
            } else {
                // Show VNI details table
                let vniFilter = filterType; // 'all', 'L2', or 'L3'
                title.textContent = vniFilter === 'all' ? 'All VNIs' : vniFilter + ' VNIs';
                
                const uniqueVnis = evpnUniqueVnis
                    .filter(vni => vniFilter === 'all' || vni.type === vniFilter)
                    .map(vni => Object.assign({}, vni));
                
                // Sort by Type (L3 first), then VNI number
                uniqueVnis.sort((a, b) => {
                    if (a.type !== b.type) return a.type === 'L3' ? -1 : 1;
                    return a.vni - b.vni;
                });
                
                html = '<table class="evpn-table"><thead><tr>' +
                    evpnSortableHeader('VNI', 0, 'number') +
                    evpnSortableHeader('Type', 1, 'string') +
                    evpnSortableHeader('VRF', 2, 'string') +
                    evpnSortableHeader('MACs', 3, 'number') +
                    evpnSortableHeader('ARPs', 4, 'number') +
                    evpnSortableHeader('Remote VTEPs', 5, 'number') +
                    '</tr></thead><tbody>';
                
                uniqueVnis.forEach(vni => {
                    const badge = vni.type === 'L2' ? 'evpn-badge-l2' : 'evpn-badge-l3';
                    html += '<tr><td data-sort-value="' + vni.vni + '">' + vni.vni +
                        '</td><td><span class="evpn-badge ' + badge + '">' + vni.type +
                        '</span></td><td>' + (vni.vrf || 'default') +
                        '</td><td data-sort-value="' + (vni.macs || 0) + '">' + (vni.macs || 0) +
                        '</td><td data-sort-value="' + (vni.arps || 0) + '">' + (vni.arps || 0) +
                        '</td><td data-sort-value="' + (vni.remote_vteps || 0) + '">' +
                        (vni.remote_vteps || 0) + (vni.isolated.length ? ' <span class="bgp-critical">none on ' +
                            vni.isolated.slice(0, 4).join(', ') + (vni.isolated.length > 4 ? ' (+' + (vni.isolated.length - 4) + ' more)' : '') + '</span>' : '') +
                        '</td></tr>';
                });
                
                html += '</tbody></table>';
                if (uniqueVnis.length === 0) html = '<p style="color:#888;text-align:center;">No VNIs found</p>';
            }
            
            body.innerHTML = html;
            initEvpnTableSorting();
            modal.classList.add('show');
        }
        
        function closeEvpnModal() {
            document.getElementById('evpnModal').classList.remove('show');
        }
        
        // Close modal on outside click
        document.getElementById('evpnModal').addEventListener('click', function(e) {
            if (e.target === this) closeEvpnModal();
        });
        
        // Close modal on Escape key
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape') closeEvpnModal();
        });
        
        // Filter functionality
        let currentFilter = 'ALL';
        let allRows = [];
        let deviceSearchActive = false;
        let selectedDevice = '';
        
        document.addEventListener('DOMContentLoaded', function() {
            // Store all table rows for filtering
            allRows = Array.from(document.querySelectorAll('#bgp-data tr'));
            
            // Add click events to summary cards
            setupCardEvents();
            
            // Initialize table sorting
            initTableSorting();
            
            // Initialize device search
            populateDeviceList();
            initDeviceSearch();
        });
        
        function setupCardEvents() {
            document.getElementById('total-devices-card').addEventListener('click', function() {
                if (parseInt(document.getElementById('total-devices').textContent) > 0) {
                    filterNeighbors('TOTAL');
                }
            });
            
            document.getElementById('total-neighbors-card').addEventListener('click', function() {
                if (parseInt(document.getElementById('total-neighbors').textContent) > 0) {
                    filterNeighbors('TOTAL');
                }
            });
            
            document.getElementById('established-card').addEventListener('click', function() {
                if (parseInt(document.getElementById('established-neighbors').textContent) > 0) {
                    filterNeighbors('ESTABLISHED');
                }
            });
            
            document.getElementById('down-card').addEventListener('click', function() {
                if (parseInt(document.getElementById('down-neighbors').textContent) > 0) {
                    filterNeighbors('DOWN');
                }
            });
        }
        
        function filterNeighbors(filterType) {
            currentFilter = filterType;
            clearBgpDetailRows();

            // Clear device search when using card filters
            if (deviceSearchActive) {
                selectedDevice = '';
                deviceSearchActive = false;
                $('#deviceSearch').val('').trigger('change');
                document.getElementById('clearSearchBtn').style.display = 'none';
            }
            
            // Clear active state from all cards
            document.querySelectorAll('.summary-card').forEach(card => {
                card.classList.remove('active');
            });
            
            const scoped = allRows.filter(row => !row.classList.contains('nfa-lifecycle-hidden'));
            const visibleRows = rows => rows.filter(row => !row.classList.contains('tf-hidden'));
            let filteredRows = allRows;
            let filterText = '';
            
            if (filterType === 'ESTABLISHED') {
                filteredRows = scoped.filter(row => row.dataset.state === 'established');
                filterText = `Showing ${visibleRows(filteredRows).length} Established Neighbors`;
                document.getElementById('established-card').classList.add('active');
            } else if (filterType === 'DOWN') {
                filteredRows = scoped.filter(row =>
                    row.dataset.state !== 'established' || 
                    row.dataset.health === 'critical' || 
                    row.dataset.health === 'warning'
                );
                filterText = `Showing ${visibleRows(filteredRows).length} Down/Problem Neighbors`;
                document.getElementById('down-card').classList.add('active');
            } else if (filterType === 'TOTAL') {
                filteredRows = allRows;
                document.getElementById('total-neighbors-card').classList.add('active');
            }
            
            // Show filter info for all filters except TOTAL
            if (filterType !== 'ALL' && filterType !== 'TOTAL') {
                document.getElementById('filter-info').style.display = 'block';
                document.getElementById('filter-text').textContent = filterText;
            } else {
                document.getElementById('filter-info').style.display = 'none';
            }
            
            // Hide all rows first
            allRows.forEach(row => row.style.display = 'none');
            
            // Show filtered rows
            filteredRows.forEach(row => row.style.display = '');
        }
        
        function clearFilter() {
            currentFilter = 'ALL';
            clearBgpDetailRows();
            document.querySelectorAll('.summary-card').forEach(card => {
                card.classList.remove('active');
            });
            document.getElementById('filter-info').style.display = 'none';
            
            // Also clear device search
            if (deviceSearchActive) {
                selectedDevice = '';
                deviceSearchActive = false;
                $('#deviceSearch').val('').trigger('change');
                document.getElementById('clearSearchBtn').style.display = 'none';
            }
            
            // Show all rows
            allRows.forEach(row => row.style.display = '');
        }
        
        // ===== Device Search Functions =====
        function initDeviceSearch() {
            $('#deviceSearch').select2({
                placeholder: 'Search Device...',
                allowClear: true,
                width: '250px',
                dropdownAutoWidth: true,
                matcher: function(params, data) {
                    if ($.trim(params.term) === '') return data;
                    if (typeof data.text === 'undefined') return null;
                    if (data.text.toLowerCase().indexOf(params.term.toLowerCase()) > -1) return data;
                    return null;
                }
            });
            
            $('#deviceSearch').on('select2:select', function(e) {
                const device = e.params.data.id;
                if (device) filterByDevice(device);
            });
            
            $('#deviceSearch').on('select2:clear', function(e) {
                clearDeviceSearch();
            });
        }
        
        function populateDeviceList() {
            const devices = new Map();  // data-device-key -> name in the first column
            allRows.forEach(row => {
                const deviceName = row.cells[0]?.textContent?.trim();
                if (deviceName) devices.set(row.dataset.deviceKey, deviceName);
            });
            
            const sortedDevices = Array.from(devices).sort((a, b) =>
                a[1].localeCompare(b[1], undefined, { numeric: true, sensitivity: 'base' })
            );
            
            const select = document.getElementById('deviceSearch');
            select.innerHTML = '<option value="">Search Device...</option>';
            sortedDevices.forEach(([key, name]) => {
                const option = document.createElement('option');
                option.value = key;
                option.textContent = name;
                select.appendChild(option);
            });
        }
        
        function filterByDevice(deviceKey) {
            if (!deviceKey) return;
            clearBgpDetailRows();

            selectedDevice = deviceKey;
            deviceSearchActive = true;
            
            // Clear card-based filter
            currentFilter = 'ALL';
            document.querySelectorAll('.summary-card').forEach(card => card.classList.remove('active'));
            
            // Match on data-device-key so this keeps working when p2p-alias
            // rewrites the displayed device names.
            let matchCount = 0;
            let displayName = deviceKey;
            allRows.forEach(row => {
                if (row.dataset.deviceKey === deviceKey) {
                    if (matchCount === 0) displayName = row.cells[0]?.textContent?.trim() || deviceKey;
                    row.style.display = '';
                    if (!row.classList.contains('nfa-lifecycle-hidden') && !row.classList.contains('tf-hidden')) matchCount++;
                } else {
                    row.style.display = 'none';
                }
            });
            
            // Show filter info
            document.getElementById('filter-info').style.display = 'block';
            document.getElementById('filter-text').textContent = 'Showing neighbors for device: ' + displayName + ' (' + matchCount + ' neighbors)';
            document.getElementById('clearSearchBtn').style.display = 'inline-block';
        }
        
        function clearDeviceSearch() {
            clearBgpDetailRows();
            selectedDevice = '';
            deviceSearchActive = false;
            $('#deviceSearch').val('').trigger('change');
            document.getElementById('clearSearchBtn').style.display = 'none';
            document.getElementById('filter-info').style.display = 'none';
            allRows.forEach(row => row.style.display = '');
        }

        // Filter the table from an anomaly card. Matches on data-device-key so
        // it keeps working when p2p-alias rewrites the displayed device names.
        function filterFromAnomaly(card) {
            const deviceKey = card && card.dataset ? card.dataset.deviceKey : '';
            if (!deviceKey) return;
            clearBgpDetailRows();

            selectedDevice = deviceKey;
            deviceSearchActive = true;

            // Clear card-based filter
            currentFilter = 'ALL';
            document.querySelectorAll('.summary-card').forEach(c => c.classList.remove('active'));

            let matchCount = 0;
            let displayName = deviceKey;
            allRows.forEach(row => {
                if (row.dataset.deviceKey === deviceKey) {
                    if (matchCount === 0) displayName = row.cells[0]?.textContent?.trim() || deviceKey;
                    row.style.display = '';
                    if (!row.classList.contains('nfa-lifecycle-hidden') && !row.classList.contains('tf-hidden')) matchCount++;
                } else {
                    row.style.display = 'none';
                }
            });

            document.getElementById('filter-info').style.display = 'block';
            document.getElementById('filter-text').textContent = 'Showing neighbors for device: ' + displayName + ' (' + matchCount + ' neighbors)';
            const clearBtn = document.getElementById('clearSearchBtn');
            if (clearBtn) clearBtn.style.display = 'inline-block';
            const table = document.getElementById('bgp-table');
            if (table) table.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }

        // Generic table sorting functionality
        let tableSortState = { column: -1, direction: 'asc' };
        
        function initTableSorting() {
            const headers = document.querySelectorAll('.sortable');
            headers.forEach(header => {
                header.addEventListener('click', function() {
                    const column = parseInt(this.dataset.column);
                    const type = this.dataset.type;
                    
                    // Toggle sort direction
                    if (tableSortState.column === column) {
                        tableSortState.direction = tableSortState.direction === 'asc' ? 'desc' : 'asc';
                    } else {
                        tableSortState.direction = 'asc';
                    }
                    tableSortState.column = column;
                    
                    // Update header styling
                    headers.forEach(h => h.classList.remove('asc', 'desc'));
                    this.classList.add(tableSortState.direction);
                    
                    // Sort table
                    sortBGPTable(column, tableSortState.direction, type);
                });
            });
        }
        
        // One collator for every comparison: localeCompare with options
        // builds a new one on each call.
        const sortCollator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });

        function sortBGPTable(columnIndex, direction, type) {
            const table = document.getElementById('bgp-table');
            const tbody = table.querySelector('tbody');
            clearBgpDetailRows();
            const rows = Array.from(tbody.rows).filter(
                row => !row.classList.contains('empty-row')
            );
            // The row that says why the table is empty stays put.
            if (!rows.length) return;
            
            // The text of a row is read once, not in every comparison.
            const keyed = rows.map(row => {
                const cell = row.cells[columnIndex];
                let text = cell.textContent.trim();
                // Extract actual text for status/health columns (remove HTML)
                if (type === 'bgp-state' || type === 'bgp-health') {
                    text = cell.querySelector('span')?.textContent || text;
                }
                return { row, text };
            });
            
            keyed.sort((a, b) => {
                const aVal = a.text;
                const bVal = b.text;
                
                let result = 0;
                
                switch(type) {
                    case 'number':
                        result = parseInt(aVal) - parseInt(bVal);
                        break;
                    case 'port':
                        result = comparePort(aVal, bVal);
                        break;
                    case 'uptime':
                        result = compareBGPUptime(aVal, bVal);
                        break;
                    case 'bgp-state':
                        result = compareBGPState(aVal, bVal);
                        break;
                    case 'bgp-health':
                        result = compareBGPHealth(aVal, bVal);
                        break;
                    case 'ratio':
                        result = compareRatio(aVal, bVal);
                        break;
                    case 'flaps':
                        result = compareFlaps(aVal, bVal);
                        break;
                    case 'string':
                    default:
                        result = sortCollator.compare(aVal, bVal);
                        break;
                }
                
                return direction === 'desc' ? -result : result;
            });
            
            // Clear tbody and add sorted rows back, as one fragment: one
            // mutation instead of one per row.
            tbody.innerHTML = '';
            const fragment = document.createDocumentFragment();
            keyed.forEach(entry => fragment.appendChild(entry.row));
            tbody.appendChild(fragment);
        }
        
        function comparePort(a, b) {
            if (a === 'N/A') return 1;
            if (b === 'N/A') return -1;
            
            // Handle port sorting (swp1, swp10, swp1s0, etc.)
            const extractPortNumber = (port) => {
                const match = port.match(/swp(\\d+)(?:s(\\d+))?/);
                if (match) {
                    const mainPort = parseInt(match[1]);
                    const subPort = match[2] ? parseInt(match[2]) : 0;
                    return mainPort * 1000 + subPort;
                }
                return port.localeCompare(b, undefined, { numeric: true });
            };
            
            return extractPortNumber(a) - extractPortNumber(b);
        }
        
        function compareBGPUptime(a, b) {
            if (a === 'never') return 1;
            if (b === 'never') return -1;
            
            // FRR prints "00:30:45", "3d02h41m", "02w2d20h", after a year "01y02w3d"
            const parseUptime = (uptime) => {
                let minutes = 0;
                
                // Handle format like "1d23h", "2w3d", etc.
                const yearMatch = uptime.match(/(\\d+)y/);
                const weekMatch = uptime.match(/(\\d+)w/);
                const dayMatch = uptime.match(/(\\d+)d/);
                const hourMatch = uptime.match(/(\\d+)h/);
                const minuteMatch = uptime.match(/(\\d+)m/);
                
                if (yearMatch) minutes += parseInt(yearMatch[1]) * 365 * 24 * 60;
                if (weekMatch) minutes += parseInt(weekMatch[1]) * 7 * 24 * 60;
                if (dayMatch) minutes += parseInt(dayMatch[1]) * 24 * 60;
                if (hourMatch) minutes += parseInt(hourMatch[1]) * 60;
                if (minuteMatch) minutes += parseInt(minuteMatch[1]);
                
                // Handle HH:MM:SS format
                const timeMatch = uptime.match(/(\\d+):(\\d+):(\\d+)/);
                if (timeMatch) {
                    minutes += parseInt(timeMatch[1]) * 60; // hours
                    minutes += parseInt(timeMatch[2]); // minutes
                    minutes += parseInt(timeMatch[3]) / 60; // seconds
                }
                
                return minutes;
            };
            
            return parseUptime(a) - parseUptime(b);
        }
        
        function compareBGPState(a, b) {
            const priority = {
                'IDLE': 0,
                'ACTIVE': 1,
                'CONNECT': 2,
                'OPENSENT': 3,
                'OPENCONFIRM': 4,
                'UNKNOWN': 5,
                'ESTABLISHED': 6
            };
            
            const aPriority = Object.prototype.hasOwnProperty.call(priority, a) ? priority[a] : 99;
            const bPriority = Object.prototype.hasOwnProperty.call(priority, b) ? priority[b] : 99;
            return aPriority - bPriority;
        }
        
        function compareBGPHealth(a, b) {
            const priority = {
                'CRITICAL': 0,
                'WARNING': 1,
                'UNKNOWN': 2,
                'HEALTHY': 3,
                'NOT UP YET': 4
            };
            
            const aPriority = Object.prototype.hasOwnProperty.call(priority, a) ? priority[a] : 99;
            const bPriority = Object.prototype.hasOwnProperty.call(priority, b) ? priority[b] : 99;
            return aPriority - bPriority;
        }
        
        function compareRatio(a, b) {
            // Parse ratio like "100/200" and compare by first number
            const getRatioValue = (ratio) => {
                const parts = ratio.split('/');
                return parseInt(parts[0]) || 0;
            };

            return getRatioValue(a) - getRatioValue(b);
        }

        function compareFlaps(a, b) {
            // Estimated counts render with a leading '~'; sort numerically.
            const getFlapValue = (value) => parseInt(String(value).replace('~', '')) || 0;
            return getFlapValue(a) - getFlapValue(b);
        }

        // Run Analysis Function
        async function runAnalysis() {
            const button = document.getElementById('run-analysis');
            const originalText = button.innerHTML;
            
            // Disable button and show loading
            button.disabled = true;
            button.innerHTML = `
                <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" style="animation: spin 1s linear infinite;">
                    <path d="M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4M12,6A6,6 0 0,0 6,12A6,6 0 0,0 12,18A6,6 0 0,0 18,12A6,6 0 0,0 12,6M12,8A4,4 0 0,1 16,12A4,4 0 0,1 12,16A4,4 0 0,1 8,12A4,4 0 0,1 12,8Z"/>
                </svg>
                Running...
            `;
            let baseline = null;
            if (typeof window.nfaCaptureAnalysisState === 'function') {
                try { baseline = await window.nfaCaptureAnalysisState('bgp'); } catch (error) { baseline = null; }
            }
            
            // Send POST request to trigger monitor
            fetch('/trigger-monitor?scope=bgp', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                }
            })
            .then(response => response.json())
            .then(data => {
                if (data.status === 'success' && data.trigger_id && data.scope === 'bgp') {
                    console.log('✅ Monitor analysis triggered successfully');
                    // Show notification
                    const notification = document.createElement('div');
                    notification.style.cssText = `
                        position: fixed;
                        top: 20px;
                        right: 20px;
                        background: #2d2d2d;
                        color: #d4d4d4;
                        padding: 15px 20px;
                        border-radius: 8px;
                        border-left: 4px solid #76b900;
                        box-shadow: 0 4px 12px rgba(0,0,0,0.4);
                        z-index: 1000;
                        font-size: 13px;
                        max-width: 350px;
                    `;
                    notification.innerHTML = `
                        <strong style="color: #76b900;">✅ Monitor Analysis Started</strong><br>
                        The BGP analysis is running in the background.<br>
                        <small style="color: #888;">Waiting for the BGP results to be published before refreshing.</small>
                    `;
                    document.body.appendChild(notification);
                    const completion = typeof window.waitForNfaAnalysisCompletion === 'function'
                        ? window.waitForNfaAnalysisCompletion(
                            baseline, { scope: 'bgp', pipelineId: data.trigger_id })
                        : new Promise(resolve => setTimeout(resolve, 35000));
                    Promise.resolve(completion)
                        .then(() => window.location.reload())
                        .catch(error => {
                            console.error('Analysis did not complete successfully:', error);
                            notification.remove();
                            alert('Analysis did not complete successfully. The previous report was kept.');
                            button.disabled = false;
                            button.innerHTML = originalText;
                        });
                } else {
                    console.error('❌ Failed to trigger monitor analysis:', data.message);
                    alert('Failed to trigger analysis. Please try again.');
                    // Restore button
                    button.disabled = false;
                    button.innerHTML = originalText;
                }
            })
            .catch(error => {
                console.error('❌ Error triggering analysis:', error);
                alert('Error triggering analysis. Please try again.');
                // Restore button
                button.disabled = false;
                button.innerHTML = originalText;
            });
        }

        // CSV Download Function
        function downloadCSV() {
            try {
                // Get current date for filename
                const now = new Date();
                const dateStr = now.toLocaleDateString('sv-SE'); // YYYY-MM-DD, of the same clock as the time
                const timeStr = now.toTimeString().slice(0, 5).replace(':', '-'); // HH-MM
                const filename = `BGP_Analysis_Report_${dateStr}_${timeStr}.csv`;
                
                // Create CSV header
                const headers = [
                    'Device',
                    'VRF',
                    'Address Family',
                    'Neighbor', 
                    'Interface',
                    'State',
                    'ASN',
                    'Uptime',
                    'Prefixes RX/TX',
                    'Messages RX/TX',
                    'Queue In/Out',
                    'Health',
                    'Flaps (24h)',
                    'Keepalive/Hold'
                ];
                
                let csvContent = '';
                
                // Get table data (only visible rows)
                const table = document.getElementById('bgp-table');
                const tbody = table.querySelector('tbody');
                const rows = tbody.querySelectorAll('tr');
                
                // Add summary stats as comments
                const scopeLabel = window.NFALifecycleScope?.label?.() || 'All Switches';
                let exportedRows = 0;
                csvContent += `# BGP Analysis Summary Report\\n`;
                csvContent += `# Generated: ${now.toLocaleString('sv-SE')}\\n`;
                csvContent += `# ${document.querySelector('.last-updated').textContent.trim()}\\n`;
                csvContent += `# Total Devices: ${document.getElementById('total-devices').textContent}\\n`;
                csvContent += `# Total Neighbors: ${document.getElementById('total-neighbors').textContent}\\n`;
                csvContent += `# Established: ${document.getElementById('established-neighbors').textContent}\\n`;
                csvContent += `# Down/Problem: ${document.getElementById('down-neighbors').textContent}\\n`;
                csvContent += `# Stale Collections: ${document.getElementById('stale-devices').textContent}\\n`;
                csvContent += `# Unknown Collections: ${document.getElementById('unknown-devices').textContent}\\n`;
                csvContent += `# Health Ratio: ${document.getElementById('health-ratio').textContent}\\n`;
                // table-filter.js column funnels hide rows with the tf-hidden
                // class instead of the display style.
                const columnFilterActive = tbody.querySelector('tr.tf-hidden') !== null;
                const filterActive = scopeLabel !== 'All Switches' || columnFilterActive ||
                    document.getElementById('filter-info').style.display === 'block';
                csvContent += `# Rows exported: ${filterActive ? 'filtered/visible subset only' : 'all neighbors'}\\n`;
                csvContent += `#\\n`;
                // The comment block comes first, as in the other analysis
                // exports: a parser that skips leading "#" lines then reads
                // the column header as the header.
                csvContent += headers.join(',') + '\\n';

                // Process each visible row
                rows.forEach(row => {
                    if (row.style.display !== 'none' && !row.classList.contains('tf-hidden')) {
                        const cells = row.querySelectorAll('td');
                        if (cells.length >= 10) {
                            const rowData = [
                                cells[0].textContent.trim(), // Device
                                row.dataset.vrf || 'default', // VRF
                                row.dataset.addressFamily || 'unknown', // Address Family
                                cells[1].textContent.trim(), // Neighbor
                                cells[2].textContent.trim(), // Interface
                                cells[3].textContent.trim(), // State
                                cells[4].textContent.trim(), // ASN
                                cells[5].textContent.trim(), // Uptime
                                cells[6].textContent.trim(), // Prefixes RX/TX
                                cells[7].textContent.trim(), // Messages RX/TX
                                cells[8].textContent.trim(), // Queue In/Out
                                cells[9].textContent.trim(), // Health
                                cells[10] ? cells[10].textContent.trim() : '0', // Flaps (24h)
                                cells[11] ? cells[11].textContent.trim() : '' // Keepalive/Hold
                            ];
                            
                            // Escape commas and quotes in data
                            const escapedData = rowData.map(field => {
                                if (field.includes(',') || field.includes('"') || field.includes('\\n')) {
                                    return '"' + field.replace(/"/g, '""') + '"';
                                }
                                return field;
                            });
                            
                            exportedRows++;
                            csvContent += escapedData.join(',') + '\\n';
                        }
                    }
                });
                
                // Create and trigger download
                csvContent = '# Analysis Scope: ' + scopeLabel.replace(/[\\r\\n]+/g, ' ') +
                    '\\n# Exported rows: ' + exportedRows + '\\n' + csvContent;
                const blob = nfaCSV(csvContent);
                const link = document.createElement('a');
                link.href = URL.createObjectURL(blob);
                link.download = filename;
                link.style.display = 'none';
                document.body.appendChild(link);
                link.click();
                document.body.removeChild(link);
                
                console.log(`✅ CSV downloaded: ${filename}`);
                
            } catch (error) {
                console.error('❌ Error generating CSV:', error);
                alert('Error generating CSV file. Please try again.');
            }
        }

    </script>
    <!-- Thresholds reference modal: the in-page threshold/explanation sections are
         relocated in here at load time and shown via the "Thresholds" toolbar button. -->
    <div id="thresholdModal" class="threshold-modal" onclick="if(event.target===this)closeThresholdsModal()">
        <div class="threshold-modal-box">
            <div class="threshold-modal-head">
                <h2>Thresholds</h2>
                <button type="button" class="threshold-modal-close" onclick="closeThresholdsModal()" title="Close">&times;</button>
            </div>
            <div id="thresholdModalBody" class="threshold-modal-body"></div>
        </div>
    </div>
    <style>
        .threshold-modal { display:none; position:fixed; inset:0; z-index:1000; background:rgba(0,0,0,0.65); }
        .threshold-modal.open { display:flex; align-items:flex-start; justify-content:center; }
        .threshold-modal-box { background:#1e1e1e; border:1px solid #3c3c3c; border-radius:8px; width:92%; max-width:920px; margin:40px 16px; max-height:85vh; display:flex; flex-direction:column; box-shadow:0 12px 48px rgba(0,0,0,0.55); }
        .threshold-modal-head { display:flex; align-items:center; justify-content:space-between; padding:14px 18px; border-bottom:1px solid #3c3c3c; }
        .threshold-modal-head h2 { margin:0; font-size:16px; color:#e0e0e0; }
        .threshold-modal-close { background:none; border:none; color:#aaa; font-size:24px; line-height:1; cursor:pointer; padding:0 6px; }
        .threshold-modal-close:hover { color:#fff; }
        .threshold-modal-body { padding:4px 18px 18px; overflow:auto; }
        .threshold-modal-body .dashboard-section { margin:14px 0 0; }
        .threshold-modal-body .dashboard-section:first-child { margin-top:6px; }
    </style>
    <script>
        (function () {
            function buildThresholdModal() {
                var body = document.getElementById('thresholdModalBody');
                if (!body) return;
                var sections = Array.prototype.slice.call(document.querySelectorAll('.dashboard-section'));
                var start = -1;
                for (var i = 0; i < sections.length; i++) {
                    var h = sections[i].querySelector('.section-header');
                    if (h && /threshold/i.test(h.textContent)) { start = i; break; }
                }
                if (start < 0) return;
                // Move the threshold section + any trailing explanation sections into the modal.
                for (var j = start; j < sections.length; j++) { body.appendChild(sections[j]); }
            }
            window.openThresholdsModal = function () { var m = document.getElementById('thresholdModal'); if (m) m.classList.add('open'); };
            window.closeThresholdsModal = function () { var m = document.getElementById('thresholdModal'); if (m) m.classList.remove('open'); };
            document.addEventListener('keydown', function (e) { if (e.key === 'Escape') window.closeThresholdsModal(); });
            buildThresholdModal();
        })();
    </script>
    <script src="/css/local-time.js?v=20261226-2"></script>
    <script src="/p2p-alias.js"></script>
    <script src="/css/table-filter.js?v=20270101-tf-10"></script>
    <script src="/css/row-window.js?v=20261205-rw-1"></script>
    <script src="/css/csv-file.js?v=20261229-1"></script>
    <script src="/css/map-link.js?v=20261225-1"></script>
    <script src="/css/analysis-guard.js?v=20260731-analysis-3"></script>
</body>
</html>
"""
        
        # Replace EVPN data placeholder with actual JSON
        html_content = html_content.replace('__EVPN_DATA_PLACEHOLDER__', evpn_per_device_json)
        html_content = html_content.replace(
            '__EVPN_UNIQUE_VNI_PLACEHOLDER__', evpn_unique_vnis_json
        )
        bgp_row_details_json = json.dumps(row_details).replace("<", "\\u003c")
        html_content = html_content.replace(
            '__BGP_ROW_DETAILS_PLACEHOLDER__', bgp_row_details_json
        )
        prefix_threshold = self.thresholds["low_prefix_threshold"]
        ratio_threshold = self.thresholds["message_ratio_threshold"]

        def grades(metric):
            limits = [f"{self.thresholds[f'{metric}_{grade}']:g}+ {grade}" for grade in ("warning", "critical")
                      if self.thresholds[f"{metric}_{grade}"] > 0]
            return ", ".join(limits) or "Disabled"

        replacements = {
            "__BGP_FLAPS_THRESHOLD__": grades("bgp_flaps"),
            "__BGP_STORM_THRESHOLD__": grades("bgp_update_storm"),
            "__BGP_DOWN_THRESHOLD__": f'{self.thresholds["bgp_down_minutes"]:g}+ minutes',
            "__BGP_QUEUE_THRESHOLD__": f'{self.thresholds["high_queue_threshold"]:g}+ messages',
            "__BGP_PREFIX_THRESHOLD__": (
                f'&lt; {prefix_threshold:g} prefixes' if prefix_threshold > 0 else 'Disabled'
            ),
            "__BGP_RATIO_THRESHOLD__": (
                f'&lt; {ratio_threshold:.0%}' if ratio_threshold > 0 else 'Disabled'
            ),
        }
        for marker, value in replacements.items():
            html_content = html_content.replace(marker, value)

        # Atomic write so a concurrent web reader never sees a half-written page.
        _atomic_write(output_file, html_content)

        # Machine-readable dashboard summaries. Additive to the HTML report and
        # carrying the exact same headline numbers/collection status it embeds.
        summary_dir = os.path.join(os.path.dirname(os.path.abspath(output_file)), "summary")
        generated_at = int(time.time())
        health_percent = (
            round(summary["health_ratio"], 1)
            if summary["health_ratio"] is not None else None
        )
        bgp_summary_payload = {
            "domain": "bgp",
            "generated_at": generated_at,
            "collection_status": bgp_coverage_status,
            "coverage_expected": expected_devices,
            "coverage_current": current_bgp_devices,
            "unresolved_neighbors": unresolved,
            "measured_health_percent": (round(summary["measured_health_ratio"], 1)
                                        if summary["measured_health_ratio"] is not None else None),
            "total_devices": summary["total_devices"],
            "total_neighbors": summary["total_neighbors"],
            "established_neighbors": summary["established_neighbors"],
            "problem_neighbors": problem_neighbors,
            "waiting_neighbors": summary["waiting_neighbors"],
            "warning_neighbors": summary["warning_neighbors"],
            "critical_neighbors": summary["critical_neighbors"],
            "stale_devices": summary["stale_devices"],
            "unknown_devices": summary["unknown_devices"],
            "flaps_24h": flaps_24h_total,
            "health_percent": health_percent,
        }
        evpn_summary_payload = {
            "domain": "evpn",
            "generated_at": generated_at,
            "collection_status": coverage_status,
            "coverage_expected": expected_devices,
            "coverage_current": current_evpn_devices,
            "total_vnis": evpn_summary["total_vnis"],
            "l2_vnis": evpn_summary["l2_vnis"],
            "l3_vnis": evpn_summary["l3_vnis"],
            "type2_routes": evpn_summary["type2_routes"],
            "type5_routes": evpn_summary["type5_routes"],
            "route_coverage": route_coverage,
            "isolated_switches": len({row["device"] for row in self.isolated_vni_rows()}),
            "isolated_vnis": self.isolated_vni_rows(),
        }
        def names(health):
            # A session is a row for each of its address families. Without the port or address behind the name of the neighbor
            return sorted({f"{row['device']} → {row['neighbor'].partition('(')[0] or row['neighbor']}" + ("" if row["vrf"] == "default" else f" ({row['vrf']})")
                           for row in row_details.values() if row["health"] == health})[:500]

        _atomic_write(
            os.path.join(summary_dir, "bgp-summary.json"),
            json.dumps({**bgp_summary_payload, "critical_names": names("CRITICAL"), "warning_names": names("WARNING"),
                        "update_storms": self.open_storms()}) + "\n",
        )
        _atomic_write(
            os.path.join(summary_dir, "evpn-summary.json"),
            json.dumps({**evpn_summary_payload, "vnis_read": sorted(self.current_evpn_stats), "fabrics": self._evpn_fabrics(), "peers": self.evpn_peers, "networks": self._bgp_networks()}) + "\n",
        )

        # Public machine-readable export: same rows the HTML table embeds
        # (problems-first order), same headline counts as bgp-summary.json.
        # I/O errors must propagate so the monitor transaction rolls back.
        export_counts = {
            key: value for key, value in bgp_summary_payload.items()
            if key not in ("domain", "generated_at", "collection_status")
        }
        # The export registry (export_artifacts.EXPORT_SCHEMAS["bgp"]) rejects
        # keys outside its ordered column tuple; flaps_24h and the storm rate
        # are page/alerting data and stay out of the machine export until the
        # registry gains the columns.
        export_rows = [
            {key: value for key, value in row.items()
             if key not in ("flaps_24h", "msg_rate_per_min", "timers",
                            "timers_configured", "timers_pending",
                            "down_since_at", "last_reset", "last_reset_at",
                            "bfd", "bfd_lost", "bfd_since", "no_prefixes_since", "prefixes_note")}
            for row in row_details.values()
        ]
        export_artifacts.write_export(
            os.path.dirname(os.path.abspath(output_file)),
            "bgp",
            export_rows,
            export_counts,
            bgp_coverage_status,
            generated_at=generated_at,
            extra={"evpn": evpn_summary_payload},
        )

if __name__ == "__main__":
    analyzer = BGPAnalyzer()
    print("BGP analyzer initialized")
    print(f"Monitoring {len(analyzer.current_bgp_stats)} devices")
