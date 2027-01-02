#!/usr/bin/env python3
"""
NFA Alert System - Network monitoring alerts for Slack
Copyright (c) 2024 LLDPq Project - Licensed under MIT License

This script analyzes monitoring data and sends alerts based on configured thresholds.
Called every 10 minutes by the nfa cron job.
"""

import hashlib
import json
import yaml
import requests
import os
import sys
import glob
import math
import time
import datetime
import fcntl
import re
import urllib.parse
from collections import Counter, namedtuple
from pathlib import Path

try:
    from . import bgp_thresholds, not_as_configured, supply_bays
    from .hardware_environment import (
        held_grade, judge_own_verdict, last_grades, metric_thresholds, parse_memory_usage, parse_platform_environment, parse_sensor_alarms,
        parse_services, parse_temperatures, parse_upkeep,
    )
    from .hardware_fans import evaluate_fan_health
    from .lldp_report import LLDPReportError, parse_lldp_report, still_heard
    from .log_lines import LOST_BY_A_BOND, at_once
    from .collection_freshness import (
        asset_timestamp_tolerance_seconds,
        parse_created_timestamp,
    )
except ImportError:  # Direct script execution has no package context.
    import bgp_thresholds
    import not_as_configured
    import supply_bays
    from hardware_environment import (
        held_grade, judge_own_verdict, last_grades, metric_thresholds, parse_memory_usage, parse_platform_environment, parse_sensor_alarms,
        parse_services, parse_temperatures, parse_upkeep,
    )
    from hardware_fans import evaluate_fan_health
    from lldp_report import LLDPReportError, parse_lldp_report, still_heard
    from log_lines import LOST_BY_A_BOND, at_once
    from collection_freshness import (
        asset_timestamp_tolerance_seconds,
        parse_created_timestamp,
    )


DEFAULT_LOAD_PER_CORE_WARNING = 1.0
DEFAULT_LOAD_PER_CORE_CRITICAL = 1.5
PIPELINE_FILE_MTIME_TOLERANCE_SECONDS = 2.0
# The daily warning of the Flap page (link_flap_analyzer.FLAPS_PER_DAY_WARNING).
LINK_FLAPS_PER_DAY_WARNING = 20


def resolve_load_per_core_thresholds(hardware_thresholds):
    """Resolve validated warning/critical thresholds in load-per-core units.

    Legacy ``system.load_average_*`` values are intentionally not accepted as
    aliases: those values are absolute loads and interpreting them as per-core
    thresholds would silently mix units.  Missing or invalid explicit keys use
    the same defaults as the hardware report.
    """
    configured = (
        hardware_thresholds if isinstance(hardware_thresholds, dict) else {}
    )
    def finite_or_default(key, default):
        try:
            value = float(configured.get(key, default))
        except (TypeError, ValueError):
            return default
        return value if math.isfinite(value) else default

    warning = finite_or_default(
        "load_per_core_warning", DEFAULT_LOAD_PER_CORE_WARNING
    )
    critical = finite_or_default(
        "load_per_core_critical", DEFAULT_LOAD_PER_CORE_CRITICAL
    )
    if (not math.isfinite(warning) or not math.isfinite(critical) or
            not 0 < warning < critical):
        return DEFAULT_LOAD_PER_CORE_WARNING, DEFAULT_LOAD_PER_CORE_CRITICAL
    return warning, critical


def parse_load_per_core(hardware_data):
    """Return (normalized load, raw 5-minute load, cores) from a collection."""
    if not isinstance(hardware_data, str):
        return None
    load_match = re.search(
        r'^CPU_INFO:\n'
        r'(?:__NFA_HARDWARE_SOURCE_STATUS__:CPU_LOAD:OK\s*\n)?'
        r'[0-9.]+\s+([0-9.]+)\s+[0-9.]+\s+',
        hardware_data,
        re.MULTILINE,
    )
    cores_match = re.search(r'^CPU_CORES:\s*(\d+)', hardware_data, re.MULTILINE)
    if not load_match or not cores_match:
        return None
    raw_load = float(load_match.group(1))
    cores = int(cores_match.group(1))
    if not math.isfinite(raw_load) or raw_load < 0 or cores <= 0:
        return None
    return raw_load / cores, raw_load, cores


def kind_of_line(line):
    """The same for lines that differ only in their numbers; another port or address is another line, as on the Logs
    page, and so is another part (PSU2, leaf-03, tenant2). By its beginning: the report cuts a line, and one with
    longer numbers at an earlier letter."""
    from process_log_data import LogAnalyzer
    # What counts, or is another one each time: 0x7f3a12c0, a UUID, a long number, Thread-12
    line = re.sub(r"\b(?:0x[0-9a-f]+|(?:[0-9a-f]+-){4}[0-9a-f]{12}|(?=[a-f]*\d)[0-9a-f]{8,})\b", "#", line, flags=re.I)
    keep = lambda number: "".join(chr(0x2460 + int(digit)) for digit in number[0])
    return LogAnalyzer._repeat_key(re.sub(
        r"(?<![\w:.-])(?!thread|worker|(?:swp|eth|bond|vlan|vni|vxlan)\d)[a-z][\w-]*(?!:[0-9a-f]{1,4}\b)",
        lambda name: re.sub(r"(?<!\d)[0-9]{1,3}(?!\d)", keep, name[0]), line, flags=re.I))[:100]


def rarest_first(texts, device=False, often=None):
    """*texts*, those first that are said once: why it broke, and not one of the ten links that went down with it.
    *device*: each begins with the name of its switch. *often*: {text: how many lines it stands for}."""
    alike, ends, name = [], {}, lambda text: text.lower().partition(".")[0]
    for text in texts:
        peer = re.search(r"%(?:ADJCHANGE|NOTIFICATION): .*?\bneighbor ([^\s(]+)(?:\((?!unknown\))([^)]*)\))?", text, re.I)
        if peer:
            other = name(peer[2]) if peer[2] else peer[1]
            ends[text] = name(text.partition(": ")[0]) if device else "", other, re.sub(r"[\d.:]+", "#", other)
        alike.append(text if peer else re.sub(r"[\d.:]+", "#", text.partition(": ")[2] if device else text))
    # A session counts as often as the busier of its ends has some with peers of one kind of name ("leaf-#"): those of a spine that
    # reboots are alike, and the one with the provider is none of them. It is a line on each end, and again with another reason: the first one
    # stands for all of them, or one session would take both places of a message
    count, busy, first = Counter(alike), Counter((end, kind) for here, other, kind in ends.values() for end in (here, other)), {}
    for text, (here, other, kind) in ends.items():
        count[text] = max(busy[here, kind], busy[other, kind]) + len(texts) * (first.setdefault(frozenset((here, other)), text) != text)
    return [text for _count, text in sorted((((often or {}).get(text, count[key]), text) for key, text in zip(alike, texts)), key=lambda row: row[0])]


def read_stable_pipeline_file(path, run_manifest=None):
    """Read a stable file and, when available, bind it to the pipeline window.

    ``run_manifest=None`` intentionally keeps this helper usable by focused
    unit/debug callers that do not run the complete monitoring pipeline.
    Production alert paths provide the validated current-run manifest.
    """
    if not path.is_file():
        raise FileNotFoundError(path)
    before = path.stat()
    content = path.read_bytes()
    after = path.stat()
    before_identity = (
        before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
    )
    after_identity = (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    )
    if before_identity != after_identity:
        raise RuntimeError("file changed while it was read")

    if isinstance(run_manifest, dict):
        if not run_manifest.get("pipeline_complete"):
            raise ValueError("current manifest is not from a complete pipeline")
        started_at = run_manifest.get("pipeline_started_at")
        if (isinstance(started_at, bool) or
                not isinstance(started_at, (int, float)) or
                not math.isfinite(started_at) or started_at <= 0):
            raise ValueError("pipeline start time is invalid")

        completed_value = run_manifest.get("completed_at")
        if not isinstance(completed_value, str) or not completed_value.strip():
            raise ValueError("pipeline completion time is invalid")
        normalized = completed_value.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        try:
            completed = datetime.datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError("pipeline completion time is invalid") from exc
        if completed.tzinfo is None:
            completed = completed.astimezone()

        file_mtime = before.st_mtime_ns / 1_000_000_000
        completed_limit = (
            completed.timestamp() + PIPELINE_FILE_MTIME_TOLERANCE_SECONDS
        )
        if file_mtime < started_at:
            raise ValueError("file predates the current pipeline")
        if file_mtime > completed_limit:
            raise ValueError("file was modified after pipeline completion")

    return content.decode("utf-8", errors="replace")


_Alert = namedtuple("_Alert", "title message severity device alert_type state after")


class NFAAlerts:
    def __init__(self, script_dir):
        self.script_dir = Path(script_dir)
        self.config_file = self.script_dir / "notifications.yaml"
        self.state_dir = self.script_dir / "alert-states"
        self.monitor_results = self.script_dir / "monitor-results"
        self.config_error = False
        self.notifications_disabled = False
        self.had_error = False
        self.run_manifest = None
        # Parsed log_summary.json is cached for the run so per-device alert
        # checks do not re-read and re-parse the whole file for every host.
        self._log_summary_loaded = False
        self._log_summary_data = None
        # Same run-cache pattern for the other per-device sources: the flap
        # and BGP history monoliths are parsed and indexed once per run, and
        # the assets/inventory snapshot is read once instead of once per host.
        self._flap_history_loaded = False
        self._flap_history_index = None
        self._flap_history_error = None
        self._bgp_history_loaded = False
        self._bgp_current_stats = None
        self._bgp_flap_events = None
        self._bgp_update_storms = None
        self._bgp_history_error = None
        self._bgp_incidents = {}
        self._watchdog_loaded = False
        self._watchdog_hosts = None
        self._watchdog_error = None
        self._hardware_grades = None
        self._inventory_devices = None
        self._asset_rows_loaded = False
        self._asset_rows = None
        self._initial_connection_failures = set()
        
        # Create state directory if it doesn't exist (like `mkdir -p`)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        
        # Load configuration
        self.config = self.load_config()
        
    _CONFIG_SECTIONS = (
        ("notifications",), ("notifications", "slack"), ("alert_types",),
        ("thresholds",), ("thresholds", "network"), ("thresholds", "hardware"),
        ("alert_strategy",), ("frequency",),
    )

    def load_config(self):
        """Load notification configuration from YAML file"""
        try:
            if not self.config_file.exists():
                print(f"❌ Configuration file not found: {self.config_file}")
                self.config_error = True
                return None
                
            with open(self.config_file, 'r') as f:
                config = yaml.safe_load(f)
                
            if not isinstance(config, dict):
                raise ValueError("configuration root must be a mapping")
            # A section whose keys are all commented out loads as None. The
            # defaults apply then, as they do when the section is absent.
            for section in self._CONFIG_SECTIONS:
                parent = config
                for name in section[:-1]:
                    parent = parent[name]
                if parent.get(section[-1]) is None:
                    parent[section[-1]] = {}
                elif not isinstance(parent[section[-1]], dict):
                    raise ValueError(f"{'.'.join(section)} must be a mapping")
            # An address without http:// is no link in Slack.
            address = str(config["notifications"].get("server_url") or "").strip()
            if address and "://" not in address:
                address = config["notifications"]["server_url"] = "http://" + address
            # Setup saved this one when it was opened through an SSH tunnel; the file comes with 100.64.1.1.
            if re.match(r"https?://(localhost|127\.[0-9.]+|\[::1\]|100\.64\.1\.1)([:/]|$)", address, re.IGNORECASE):
                config["notifications"]["server_url"] = ""

            if not config.get('notifications', {}).get('enabled', False):
                print("Notifications disabled in config")
                self.notifications_disabled = True
                return None
                
            return config
        except Exception as e:
            print(f"❌ Error loading config: {e}")
            self.config_error = True
            return None

    def monitor_is_stale(self):
        """Return True when the most recent monitor run was not publishable."""
        marker = self.monitor_results / ".nfa-stale"
        if not marker.exists():
            return False
        try:
            reason = marker.read_text(encoding="utf-8", errors="replace").strip()
        except OSError as exc:
            reason = f"could not read stale marker: {exc}"
        print(f"❌ Monitoring results are stale; alerts were not evaluated ({reason})")
        self.had_error = True
        return True

    def load_run_manifest(self):
        """Load and validate the manifest for the completed analysis bundle."""
        manifest_file = self.monitor_results / ".nfa-current.json"
        if not manifest_file.exists():
            print(f"❌ Current-run manifest is missing: {manifest_file}")
            self.had_error = True
            return False

        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict) or manifest.get("status") != "current":
                raise ValueError("manifest status is not current")
            pipeline_id = manifest.get("pipeline_id")
            if (manifest.get("pipeline_complete") is not True or
                    not isinstance(pipeline_id, str) or
                    not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", pipeline_id)):
                raise ValueError("manifest is not from one complete pipeline")

            analyses = manifest.get("analyses")
            skipped = manifest.get("skipped", [])
            device_count = manifest.get("device_count")
            if (not isinstance(analyses, list) or
                    any(not isinstance(item, str) or not item for item in analyses)):
                raise ValueError("manifest analyses must be a list of names")
            if (not isinstance(skipped, list) or
                    any(not isinstance(item, str) or not item for item in skipped)):
                raise ValueError("manifest skipped must be a list of names")
            if (isinstance(device_count, bool) or
                    not isinstance(device_count, int) or device_count < 0):
                raise ValueError("manifest device_count must be a non-negative integer")

            skipped_set = set(skipped)
            required_analyses = {"bgp", "flap", "ber", "hardware", "log"}
            for optional_analysis in ("optical", "duplicate", "evpn-mh", "pfc-ecn"):
                if optional_analysis not in skipped_set:
                    required_analyses.add(optional_analysis)
            missing_analyses = sorted(required_analyses.difference(analyses))
            if missing_analyses:
                raise ValueError(
                    "manifest is missing completed analyses: "
                    + ", ".join(missing_analyses)
                )

            sources = manifest.get("sources")
            expected_source_paths = {
                "assets": ".pipeline-inputs/assets.ini",
                "lldp": ".pipeline-inputs/lldp_results.ini",
            }
            if not isinstance(sources, dict):
                raise ValueError("manifest source identities are missing")
            for name, expected_path in expected_source_paths.items():
                identity = sources.get(name)
                if (not isinstance(identity, dict) or
                        identity.get("path") != expected_path or
                        not isinstance(identity.get("sha256"), str) or
                        re.fullmatch(r"[a-f0-9]{64}", identity["sha256"], re.I) is None or
                        isinstance(identity.get("size"), bool) or
                        not isinstance(identity.get("size"), int) or
                        identity["size"] < 0 or
                        isinstance(identity.get("mtime_ns"), bool) or
                        not isinstance(identity.get("mtime_ns"), int) or
                        identity["mtime_ns"] < 0):
                    raise ValueError(f"manifest {name} source identity is invalid")

            completed_at = manifest.get("completed_at")
            if not isinstance(completed_at, str) or not completed_at.strip():
                raise ValueError("manifest completed_at is missing")
            normalized_time = completed_at.strip()
            if normalized_time.endswith("Z"):
                normalized_time = normalized_time[:-1] + "+00:00"
            completed = datetime.datetime.fromisoformat(normalized_time)
            if completed.tzinfo is None:
                completed = completed.astimezone()

            age_seconds = time.time() - completed.timestamp()
            if age_seconds < -300:
                raise ValueError("manifest completion time is in the future")
            max_age_seconds = manifest.get("max_age_seconds")
            if max_age_seconds is None:
                # Compatibility for one pre-upgrade generation. New manifests
                # carry the same policy consumed by the web/API surfaces.
                max_age_seconds = self.get_frequency_seconds(
                    "data_stale_minutes", 30
                )
            if (isinstance(max_age_seconds, bool) or
                    not isinstance(max_age_seconds, (int, float)) or
                    not math.isfinite(float(max_age_seconds)) or
                    max_age_seconds < 0):
                raise ValueError("manifest maximum age is invalid")
            if age_seconds > max_age_seconds:
                raise ValueError(
                    f"manifest is stale ({age_seconds / 60:.1f} minutes old)"
                )
            return manifest
        except (OSError, OverflowError, ValueError, TypeError,
                json.JSONDecodeError) as exc:
            print(f"❌ Could not read current-run manifest: {exc}")
            self.had_error = True
            return False

    def source_matches_run_manifest(self, source_name, path):
        """Verify that a summary source is exactly the file monitor consumed."""
        if not isinstance(self.run_manifest, dict):
            return True
        if not self.run_manifest.get("pipeline_complete"):
            print("❌ Monitoring manifest is not from a complete assets/LLDP pipeline")
            self.had_error = True
            return False
        identity = self.run_manifest.get("sources", {}).get(source_name)
        if not isinstance(identity, dict):
            print(f"❌ Monitoring manifest lacks {source_name} source identity")
            self.had_error = True
            return False
        try:
            before = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            after = path.stat()
            stable_identity = (
                before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
            ) == (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
            )
            matches = (
                path.is_file()
                and stable_identity
                and identity.get("sha256") == digest
                and identity.get("size") == before.st_size
                and identity.get("mtime_ns") == before.st_mtime_ns
            )
        except (OSError, TypeError, ValueError):
            matches = False
        if not matches:
            print(
                f"❌ {source_name} changed or does not belong to the current "
                "monitoring pipeline"
            )
            self.had_error = True
            return False
        return True
    
    # Older senders wrote timestamps when Slack was muted. An active state
    # without a receipt needs one confirmation before any recovery.
    _RECEIPT_ALERTS = {"cpu_temp", "asic_temp", "fan_speed", "bgp_session_flaps",
                       "availability", "reachability"}

    def get_alert_state(self, device, alert_type, *, require_receipt=True):
        """Get the last alert state for a device/alert combination"""
        state_file = self.state_dir / f"{device}_{alert_type}.state"
        if state_file.exists():
            try:
                with open(state_file, 'r') as f:
                    state = f.read().strip()
                if (require_receipt and alert_type in self._RECEIPT_ALERTS
                        and self._state_severity_rank(state)):
                    receipt = self._alert_marker_file(device, alert_type, "delivered")
                    if not receipt.is_file() or not self._state_severity_rank(receipt.read_text()):
                        return "UNKNOWN"
                return state
            except OSError as exc:
                print(f"❌ Error reading alert state: {exc}")
                self.had_error = True
        return "UNKNOWN"

    def _unconfirmed_incident(self, device, alert_type):
        """Whether an older version left this alert open without a receipt.

        It was sent, unless Slack was muted at the time. Its end is worth one
        message that says so; nothing else would close it.
        """
        if (alert_type not in self._RECEIPT_ALERTS or not self._slack_enabled()
                or not self.config.get('frequency', {}).get('send_recovery', True)
                or self.get_alert_state(device, alert_type) != "UNKNOWN"):
            return False
        stored = self.get_alert_state(device, alert_type, require_receipt=False)
        return (self._state_severity_rank(stored) > 0
                and self._read_marker_time(device, alert_type, "timestamp") is not None)

    def _atomic_write_state(self, destination, value):
        """Atomically write alert state so a failed write cannot truncate it."""
        temporary = destination.with_name(
            f".{destination.name}.tmp.{os.getpid()}.{time.time_ns()}"
        )
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                handle.write(str(value))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
            return True
        except OSError as exc:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
            print(f"❌ Error saving alert state: {exc}")
            self.had_error = True
            return False
    
    def set_alert_state(self, device, alert_type, state):
        """Save the current alert state"""
        state_file = self.state_dir / f"{device}_{alert_type}.state"
        return self._atomic_write_state(state_file, state)

    def _alert_marker_file(self, device, alert_type, marker):
        """Return a state marker path for an alert."""
        return self.state_dir / f"{device}_{alert_type}.{marker}"

    def _read_marker_time(self, device, alert_type, marker):
        marker_file = self._alert_marker_file(device, alert_type, marker)
        try:
            return float(marker_file.read_text().strip())
        except FileNotFoundError:
            return None
        except (OSError, TypeError, ValueError) as exc:
            print(f"❌ Error reading alert {marker}: {exc}")
            self.had_error = True
            return None

    def _write_marker_time(self, device, alert_type, marker):
        marker_file = self._alert_marker_file(device, alert_type, marker)
        return self._atomic_write_state(marker_file, time.time())

    def record_alert_attempt(self, device, alert_type):
        """Record a delivery attempt without claiming the alert was delivered."""
        return self._write_marker_time(device, alert_type, "attempt")

    def record_alert_delivery(self, device, alert_type, current_state):
        """Persist state and rate-limit timestamp only after successful delivery."""
        state_saved = self.set_alert_state(device, alert_type, current_state)
        if not state_saved:
            # Keep the attempt marker so retry backoff still applies, but never
            # claim a delivery timestamp when the delivered state was not saved.
            return False
        if alert_type in self._RECEIPT_ALERTS:
            # Keep the actual delivery distinct from a later CRITICAL ->
            # WARNING observation which only re-arms the next escalation.
            receipt = self._alert_marker_file(device, alert_type, "delivered")
            if not self._atomic_write_state(receipt, current_state):
                return False
        scope = self._bgp_incidents.get((device, alert_type))
        if scope is not None:
            if not self._atomic_write_state(
                    self._alert_marker_file(device, alert_type, "peers"),
                    json.dumps(scope, sort_keys=True)):
                return False
        if alert_type == "link_flaps" and device in getattr(self, "_flap_incidents", {}):
            # Only a successful webhook changes the set of notified ports.
            if not self._atomic_write_state(
                    self._alert_marker_file(device, alert_type, "ports"),
                    json.dumps(sorted(self._flap_incidents[device]))):
                return False
        timestamp_saved = self._write_marker_time(device, alert_type, "timestamp")
        attempt_cleared = self._clear_alert_attempt(device, alert_type)
        if not self._state_severity_rank(current_state):
            # Its end was told: what is there again within the hour is news, and comes and goes (_news)
            known = self._alert_marker_file(device, alert_type, "known")
            try:
                last, _said, rows = json.loads(known.read_text())
                self._atomic_write_state(known, json.dumps([last, {}, [[name, grade, False, *times] for name, grade, _told, *times in rows]]))
            except (OSError, ValueError, TypeError):
                pass
        return timestamp_saved and attempt_cleared

    def _clear_alert_attempt(self, device, alert_type):
        """A committed transition supersedes both retries and deferred recovery."""
        try:
            for marker in ("attempt", "rearmed"):
                self._alert_marker_file(device, alert_type, marker).unlink(missing_ok=True)
            return True
        except OSError as exc:
            print(f"❌ Error clearing alert markers: {exc}")
            self.had_error = True
            return False

    def record_state_without_delivery(self, device, alert_type, current_state):
        """Advance an intentionally silent state transition (for disabled recovery)."""
        state_saved = self.set_alert_state(device, alert_type, current_state)
        attempt_cleared = self._clear_alert_attempt(device, alert_type)
        return state_saved and attempt_cleared

    def get_frequency_seconds(self, key, default_minutes):
        """Read a non-negative frequency setting while accepting YAML numbers/strings."""
        try:
            minutes = float(
                self.config.get('frequency', {}).get(key, default_minutes)
            )
        except (AttributeError, TypeError, ValueError):
            minutes = default_minutes
        return max(minutes, 0) * 60

    def get_data_max_age_seconds(self):
        """Return the current manifest's cross-surface freshness policy."""
        run_manifest = getattr(self, "run_manifest", None)
        if isinstance(run_manifest, dict):
            value = run_manifest.get("max_age_seconds")
            if (not isinstance(value, bool) and isinstance(value, (int, float))
                    and math.isfinite(float(value)) and value >= 0):
                return float(value)
        return self.get_frequency_seconds("data_stale_minutes", 30)
    
    @staticmethod
    def _state_severity_rank(state):
        """Coarse severity rank of an alert state for escalation checks.

        Composite states (``CRITICAL:2:0:1``) lead with their severity token.
        The token may name a second condition after ``+``
        (``WARNINGS+DOWN``, ``WARNINGS+UNPLUGGED``): a warning on top of a
        link-down, unreadable or unplugged state ranks above either one
        alone and below CRITICAL.
        """
        token = str(state).split(":", 1)[0].upper()
        base, _, second = token.partition("+")
        if base in {"CRITICAL", "OUTAGE"}:
            return 2
        if base.startswith("WARNING") or base in {"DOWN", "UNPLUGGED"}:
            return 1.5 if second else 1
        return 0

    SAME_FAULT_SECONDS = 3600
    # What came back this lately is known to come and go
    FLAPPING_SECONDS = 6 * 3600

    def _remember(self, now, path, items, told_before=None, unread=()):
        """(what the last message said, {name: grade}; {(name, grade): [told, last seen, back since]}) of the file *path*.

        A grade that was told is known for as long as it is there and for an hour after that (and
        ten minutes: what is there in one scan of every hour comes a little earlier or later). What
        comes back later is news, and for some hours still known to come and go.
        *told_before*: what the state of the alert names. An older version kept nothing else, and
        an MLAG pair that was first seen from one side has another name now. One of *unread* is
        what it was at the last look, there or gone.
        """
        try:
            last, said, rows = json.loads(path.read_text())
            before = {name: grade for name, grade in (told_before or {}).items() if name not in {row[0] for row in rows}}
            known = {(name, level): [True, last, 0] for name, grade in before.items() for level in range(1, grade + 1)}
            for name, grade, told, seen, back in rows:
                recent = seen >= last or self._within(seen, self.SAME_FAULT_SECONDS + 600)
                if recent or self._within(back, self.FLAPPING_SECONDS):
                    # What only counts as told (the time when it began, see _news) does so for as long as it is there
                    known[name, grade] = [(last if told == "beside" else told) if seen >= last else told is True and recent, seen, back]
            said = {**said, **before}
        except (OSError, ValueError, TypeError):
            last, said = now, dict(told_before or {})
            known = {(name, level): [True, now, 0] for name, grade in said.items() for level in range(1, grade + 1)}
        for (name, grade), row in known.items():
            if items.get(name, 0) >= grade and (name not in unread or row[1] >= last):
                row[1:] = now, now if row[1] < last else row[2]
        return said, known

    @staticmethod
    def _last_look(path, kinds):
        """(those of these words behind which it had something with a name, and not one that nobody was told of;
        {(name, grade): when it was seen last})."""
        try:
            last, _said, rows = json.loads(path.read_text())
            there = [name.partition(" ") for name, _grade, told, seen, _back in rows if told and seen >= last]
            return {word for word, _, name in there if word in kinds and name}, {(name, grade): seen for name, grade, _told, seen, _back in rows}
        except (OSError, ValueError, TypeError):
            return set(), {}

    REPORT_SECONDS = 3 * 3600       # so long the log report keeps a line

    def _happened_again(self, now, known, written, seen_before):
        """What was *written* ({name: when}) since it was seen last is an event, and no state that comes and goes: when it is
        back, or nobody has looked for as long as the report keeps a line."""
        for key, row in known.items():
            seen = seen_before.get(key, now)
            if written.get(key[0], 0) > seen and (row[2] == now or not self._within(seen, self.REPORT_SECONDS)):
                row[0] = False

    def _keep(self, now, path, said, known):
        return self._atomic_write_state(path, json.dumps([now, said, [[*key, *row] for key, row in known.items()]]))

    def _flapping(self, known):
        """The names that are known to come and go: they came back lately. None for somebody who wants every message."""
        return {name for (name, _grade), (_told, _seen, back) in known.items()
                if self._within(back, self.FLAPPING_SECONDS)} if self._end_wait_seconds() else set()

    def _leave_out(self, known, items):
        """What a message leaves out, or gives a lower grade, is over for its reader: its return is news.

        Not so for what comes and goes, unless it has stayed away for an hour: then its end is told.
        """
        flapping = self._flapping(known)
        for (name, grade), row in known.items():
            row[0] = row[0] and (items.get(name, 0) >= grade or name in flapping and self._within(row[1], self.SAME_FAULT_SECONDS))

    def _news(self, device, alert_type, items, told_before=None, unread=(), alone=(), lasting=False, written={}, waits=False):
        """(those of *items*, {name: grade}, that nobody was told of, or only with a lower grade; what notes that they were told).

        When its end was told, or a message left it out, a fault is news again. One that was gone
        in between makes the message about its end wait (_end_waits). One that came and went before
        a message left it out is news when it has stayed for an hour. *told_before* and *unread*:
        see _remember. *alone*: one of these that begins beside another of its kind, the first word
        of their names, is on the page only and counts as told while it is there, for an hour when it
        is a state (*lasting*). Else it is news until it is told. *waits*: so does each of them, beside
        something worse. *written*: {name: when}, of what is an event and no state: one that happens
        again is news.
        """
        now, path = time.time(), self._alert_marker_file(device, alert_type, "known")
        there, seen_before = self._last_look(path, {name.partition(" ")[0] for name in alone})
        said, known = self._remember(now, path, items, told_before, unread)
        self._happened_again(now, known, written, seen_before)
        for name in alone:
            key, beside = (name, items[name]), waits or name.partition(" ")[0] in there
            told, _seen, back = known.get(key, (False, now, 0))
            if key not in known or back == now:         # it begins
                known[key] = [told or beside and now, now, back]
                if beside:
                    said[name] = items[name]
        news = set()
        for name, grade in items.items():
            told, _seen, back = known.get((name, grade), (False, 0, 0))
            if lasting and told is not True and not self._within(told, self.SAME_FAULT_SECONDS):
                told = False
            if name not in unread and (not told or grade > said.get(name, 0) and not self._within(back, self.SAME_FAULT_SECONDS)):
                news.add(name)
        if known:
            self._keep(now, path, said, known)

        def told_now(sent, named=items):
            """For *after* of the message. It shows them all; those not *named* are told for good later."""
            if sent and named:
                self._leave_out(known, items)
                known.update({(name, level): [True, now, known.get((name, level), (0, 0, 0))[2]]
                              for name, grade in named.items() for level in range(1, grade + 1)})
                return self._keep(now, path, items, known)
            return sent
        return news, told_now

    # What leaves the last hours by itself, by its count: each one is told, and not that one of several is gone
    PASSING = {"critical log entries": "critical log line of ", "critical link flaps": "flapping port "}
    NAMED = "each line and port by its name"        # in the file of a version that names them
    # Each critical port has a name since 0.1.87, and counted before: {number: the first words of the names}
    COUNTED = {"critical BER": "critical errors on ", "critical optics": "critical optics in "}

    def _summary_said(self):
        """{name: grade or count} of what the last summary said."""
        try:
            return json.loads(self._alert_marker_file("network_summary", "last_summary", "known").read_text())[1]
        except (OSError, ValueError, IndexError):
            return {}

    def _summary_due(self, items, serious=False, written={}):
        """(whether the summary has something to tell, "news" when that is new or worse, what notes that it was told, {what comes and goes and is not there: grade or count}) of *items*, {name: grade or count}, of which something is critical (*serious*).

        What the last one did not say, and no other of the last hour, is told at once. What comes and
        goes is told once: that it is over, or less, or there again, has to last for an hour. *written*:
        see _happened_again.
        """
        now, path = time.time(), self._alert_marker_file("network_summary", "last_summary", "known")
        _beside, seen_before = self._last_look(path, ())
        said, known = self._remember(now, path, items)
        self._happened_again(now, known, written, seen_before)
        if self.NAMED not in said:       # an older version counted them: what is there now is what it told
            told = {name: grade for count, passing in self.PASSING.items() if said.get(count, 0) > 0
                    for name, grade in items.items() if name.startswith(passing)}
            said.update(told)
            said[self.NAMED] = 0
            known.update({(name, grade): [True, now, 0] for name, grade in told.items()})
        for count, words in self.COUNTED.items():
            named = {name: grade for name, grade in items.items() if name.startswith(words)}
            if named and said.pop(count, 0):        # the version before told their number: of those that are there now
                said.update(named)
                known = {key: row for key, row in known.items() if key[0] != count}
                known.update({(name, grade): [True, now, 0] for name, grade in named.items()})
        # What passed without a word, and is there again after more than an hour, is news
        still = {name for (name, _grade), (told, _seen, _back) in known.items() if told}
        said = {name: grade for name, grade in said.items() if name in still or not name.startswith((*self.PASSING.values(),))}
        if known:
            self._keep(now, path, said, known)
        height = dict(said)
        for (name, level), (told, _seen, _back) in known.items():
            if told:
                height[name] = max(level, height.get(name, 0))
        flapping, recently = self._flapping(known), self.SAME_FAULT_SECONDS
        less = {}
        for (name, level), (_told, seen, _back) in known.items():
            if name in flapping and level > items.get(name, 0) and self._within(seen, recently):
                less[name] = max(level, less.get(name, 0))
        waits = less.keys() | {name for (name, _level), (_told, _seen, back) in known.items() if name in flapping and self._within(back, recently)}
        # Of critical ones without a name there can be fewer: three at times, and one now. That the last line has
        # left the three hours of the report is no news while something else is critical
        passed = {name for name in {*said, *less} - items.keys() if name.startswith((*self.PASSING.values(),))
                  or name == "critical log entries" and serious}
        away = {name: level for name, level in less.items() if (name not in items or name.startswith("critical ")) and name not in passed}
        due = (any(grade > height.get(name, 0) for name, grade in items.items()) and "news"
               or any(said.get(name, 0) != items.get(name, 0) for name in {*said, *items} - waits - passed))

        def told_now():
            self._leave_out(known, items)
            known.update({(name, grade): [True, now, known.get((name, grade), (0, 0, 0))[2]] for name, grade in items.items()})
            # Of what comes and goes it says just that: there for an hour, or gone for one, is something else
            return self._keep(now, path, {**items, **dict.fromkeys(away, -1), self.NAMED: 0}, known)
        return due, told_now, {name: level for name, level in away.items() if not name.startswith("number ")}

    def _nothing_new(self, device, alert_type, state, told):
        """True when what is left of the *told* state is no message: the same, or some of it is well again.

        Its end is told with the last one. When only warnings are left they take the place of what
        was critical, unless that comes and goes.
        """
        if self._state_severity_rank(state) >= self._state_severity_rank(told):
            if not self.set_alert_state(device, alert_type, state):
                self.had_error = True
            return True
        return self._end_waits(device, alert_type, state)

    def _end_waits(self, device, alert_type, state="OK"):
        """What is known to come and go has to stay away for an hour before its end is told.

        Only what is worse than *state*: warnings that come and go do not keep alive what was critical.
        """
        try:
            last, _said, rows = json.loads(self._alert_marker_file(device, alert_type, "known").read_text())
            return any(grade > self._state_severity_rank(state) and seen < last and self._within(seen, self._end_wait_seconds())
                       and self._within(back, self.FLAPPING_SECONDS) for _name, grade, _told, seen, back in rows)
        except (OSError, ValueError, TypeError):
            return False

    def _end_wait_seconds(self):
        """None of it for somebody who wants every message."""
        return self.SAME_FAULT_SECONDS if self.get_frequency_seconds('min_interval_minutes', 30) else 0

    def should_send_alert(self, device, alert_type, current_state, news=False):
        """Check if we should send an alert based on state changes and frequency limits

        *news*: something in this state was not told yet (_news), whatever the state was before.
        """
        if not self.config:
            return False

        last_state = self.get_alert_state(device, alert_type)

        # A good observation separates incidents even when a recovery is
        # throttled or its webhook fails. Keep the last delivery intact to
        # retry that recovery if the next sample is still good. A new fault
        # supersedes it, subject to the normal failed-attempt backoff.
        if self._state_severity_rank(last_state):
            rearmed = self._alert_marker_file(device, alert_type, "rearmed")
            if current_state.partition(":")[0] == "OK":
                if self._slack_enabled() and not rearmed.is_file():
                    self._write_marker_time(device, alert_type, "rearmed")
                if self._end_waits(device, alert_type):
                    return False
            elif self._state_severity_rank(current_state) and rearmed.is_file():
                return self._delivery_due(device, alert_type, current_state, "OK")

        # Only alert on state changes
        if current_state == last_state:
            if alert_type == "link_flaps" and current_state != "OK":
                previous = self._flap_incident_ports(device)
                if previous and getattr(self, "_flap_incidents", {}).get(device, set()) - previous:
                    # A new critical port is an escalation of its own. Keep
                    # warning throttling and webhook retry backoff intact.
                    baseline = "OK" if current_state == "CRITICAL" else last_state
                    return self._delivery_due(device, alert_type, current_state, baseline)
            # A new peer can enter an incident that is still open for a
            # different, unmeasured peer. Retry failed deliveries as usual.
            scope = self._bgp_incidents.get((device, alert_type))
            if scope:
                previous = self._read_bgp_incident(device, alert_type)
                if previous and any(self._state_severity_rank(level) >
                                    self._state_severity_rank(previous.get(peer))
                                    for peer, level in scope.items()):
                    return self._delivery_due(device, alert_type, current_state, "OK")
            return news and self._delivery_due(device, alert_type, current_state, last_state)

        # Nothing was ever reported for this device and alert (first run, a
        # new or renamed device, a new alert type): a healthy reading is the
        # baseline, not a recovery. Without this the first enabled run sent
        # one "recovered" message per device and alert type.
        if last_state == "UNKNOWN" and self._state_severity_rank(current_state) == 0:
            if self._unconfirmed_incident(device, alert_type):
                return self._delivery_due(device, alert_type, current_state, last_state)
            self.record_state_without_delivery(device, alert_type, current_state)
            return False

        return self._delivery_due(device, alert_type, current_state, last_state)

    def _repeat_seconds(self):
        """The shortest time between two messages of one kind: a tenth less than it is set to, five minutes at most.

        Scans do not take equally long: every second one that came three scans after the last
        message, for 30 minutes, was some seconds early and waited for the next scan.
        """
        seconds = self.get_frequency_seconds('min_interval_minutes', 30)
        return seconds - min(seconds / 10, 300)

    def _delivery_due(self, device, alert_type, current_state, last_state):
        """Check delivery timing separately from the observed transition."""

        # Check minimum interval (prevent spam). A severity escalation (e.g.
        # WARNING -> CRITICAL) must not wait out the throttle; repeats,
        # de-escalations and recoveries keep it.
        escalated = (self._state_severity_rank(current_state) >
                     self._state_severity_rank(last_state))
        if not escalated:
            last_delivery = self._read_marker_time(device, alert_type, "timestamp")
            if self._within(last_delivery, self._repeat_seconds()):
                return False

        # A failed webhook remains pending, but rapid/manual invocations should not
        # hammer Slack. This marker is deliberately separate from last delivery.
        retry_interval = self.get_frequency_seconds('retry_interval_minutes', 5)
        last_attempt = self._read_marker_time(device, alert_type, "attempt")
        if self._within(last_attempt, retry_interval):
            return False
            
        return True

    @staticmethod
    def _only_counts_decreased(previous_state, state):
        """True when a ``SEVERITY:n:n`` state kept its severity and no count
        went up: an event aged out of its window, which is not news."""
        previous, current = str(previous_state).split(":"), str(state).split(":")
        if len(previous) != len(current) or len(current) < 2 or previous[0] != current[0]:
            return False
        try:
            before = [int(value) for value in previous[1:]]
            after = [int(value) for value in current[1:]]
        except ValueError:
            return False
        return after != before and all(a <= b for a, b in zip(after, before))

    @staticmethod
    def _within(marker_time, seconds):
        """True while *seconds* have not passed since *marker_time*.

        A marker in the future (the clock was set back) is not a reason to
        stay silent until it is reached.
        """
        if marker_time is None:
            return False
        return 0 <= time.time() - marker_time < seconds
    
    def _slack_enabled(self):
        return bool(self.config and self.config.get("notifications", {}).get("slack", {}).get("enabled"))

    def send_notification(self, title, message, severity, device, alert_type=""):
        """Send notification to configured channels and report delivery success."""
        if not self.config:
            return False
            
        # Color mapping
        colors = {
            "CRITICAL": "#FF0000",  # Red
            "WARNING": "#FFA500",   # Orange  
            "INFO": "#0066CC",      # Blue
            "RECOVERED": "#00AA00"  # Green
        }
        
        color = colors.get(severity, "#808080")
        timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        # Send to Slack
        slack_config = self.config.get('notifications', {}).get('slack', {})
        if not self._slack_enabled():
            # Preserve the existing disabled-channel behavior: there is no
            # requested delivery to retry.
            return True
        if not slack_config.get('webhook'):
            print("❌ Slack notification enabled but webhook is empty")
            self.had_error = True
            return False
        delivered = self.send_slack_message(
            title, message, color, device, timestamp, slack_config
        )
        if not delivered:
            self.had_error = True
        return delivered

    def send_stateful_notification(self, title, message, severity, device,
                                   alert_type, current_state, after=None):
        """Attempt an alert and advance its state only after delivery succeeds.

        While a run goes from switch to switch the alert only joins the
        others (see _deliver_held). ``after`` is called with the outcome.
        """
        if not self._slack_enabled():
            # Muted is a successful no-op. Leave the last delivered incident
            # and its markers intact so unmuting compares against real delivery.
            return True
        if severity == "RECOVERED" and self._unconfirmed_incident(device, alert_type):
            severity = "INFO"
            message += (". An older version reported the alert and kept no delivery "
                        "receipt of it")
        alert = _Alert(title, message, severity, device, alert_type, current_state, after)
        if self._held is not None:
            self._held.append(alert)
            return True
        return self._deliver([alert], title, message, device)

    def _deliver(self, alerts, title, message, device):
        """Send one message for these alerts and keep the outcome of each."""
        alert_type = alerts[0].alert_type
        if self._slack_wait_left > 0:
            for alert in alerts:
                self.record_alert_attempt(alert.device, alert_type)
        delivered = self.send_notification(title, message, alerts[0].severity, device, alert_type)
        kept = [delivered and self.record_alert_delivery(alert.device, alert_type, alert.state)
                for alert in alerts]
        for alert, outcome in zip(alerts, kept):
            if alert.after:
                alert.after(outcome)
        return all(kept)

    # The alerts of a run while it goes from switch to switch.
    _held = None

    def _deliver_held(self):
        """Send what the run found: one alert on more than five switches is one message."""
        held, self._held = self._held or [], None
        groups = {}
        for alert in held:
            groups.setdefault((alert.alert_type, alert.title, alert.severity), []).append(alert)
        for (alert_type, title, severity), alerts in groups.items():
            if len(alerts) <= 5:
                for alert in alerts:
                    self._deliver([alert], title, alert.message, alert.device)
                continue
            count = f"{len(alerts)} switches"
            names = f"{', '.join(alert.device for alert in alerts[:3])} ... and {len(alerts) - 3} more"
            text = f"{names}. {alerts[0].message}"
            if len({alert.message for alert in alerts}) > 1:
                kinds = {}
                for alert in alerts:
                    # Each one has another port or neighbor: three examples of the same, and the disk that fails was not told
                    kinds.setdefault(re.sub(r"[\d.:]+", "#", alert.message), []).append(alert)
                # What most of them say, and then what the fewest do
                most, *others = sorted(kinds.values(), key=len, reverse=True)
                text = f"{names}. For example " + "; ".join(
                    f"{alert.device}: {alert.message}" for alert, *_same in [most, *sorted(others, key=len)][:3]) + (
                    f" (+{len(kinds) - 3} other)" if len(kinds) > 3 else "")
            if alert_type == "bgp_neighbors" and severity == "CRITICAL":
                title, text = "🔥 BGP down", self._lost_by([alert.device for alert in alerts]) + names
            elif alert_type == "bgp_neighbors" and severity == "RECOVERED":
                title = "BGP is back"
            self._deliver(alerts, f"{title} on {count}", text, count)

    # An outage can make many messages, and may cut this server off from Slack.
    # The next scan waits for this run, so a run loses at most about a minute
    # on Slack; the next run sends what is left.
    _slack_wait_left = 60

    def _post_to_slack(self, webhook, payload):
        """Send one message, again after a pause when Slack asks for one (429)."""
        while True:
            started = time.monotonic()
            try:
                response = requests.post(webhook, json=payload, timeout=10)
            except requests.exceptions.RequestException:
                self._slack_wait_left -= time.monotonic() - started
                raise
            if response.status_code != 429:
                return response
            try:
                pause = max(1, int(response.headers.get("Retry-After", "")))
            except ValueError:
                pause = 10
            self._slack_wait_left -= pause
            if self._slack_wait_left < 0:
                return response
            time.sleep(pause)

    def send_slack_message(self, title, message, color, device, timestamp, slack_config):
        """Send message to Slack"""
        if self._slack_wait_left <= 0:
            print(f"Slack alert left for the next run: {title}")
            return False
        try:
            # Without an address there is no link: one to "localhost" leads each reader to their own computer.
            server_url = str(self.config.get('notifications', {}).get('server_url') or '')
            base_url = server_url.rstrip('/')
            if not base_url:
                actions = []
            elif re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.()-]*', str(device)):
                name = urllib.parse.quote(str(device), safe='')
                # The device page is for admins, the map for every account.
                actions = [
                    {"type": "button", "text": "View Details",
                     "url": f"{base_url}/device.html?device={name}"},
                    {"type": "button", "text": "Show on Map",
                     "url": f"{base_url}/topology/v3.html?device={name}"},
                ]
            else:
                # "Network Summary" is not a device: its button led to
                # device.html?device=Network Summary, a page for nothing.
                actions = [{"type": "button", "text": "View Dashboard", "url": base_url}]

            def plain(text):
                # A neighbor chooses its own name and a program its log line:
                # "<!channel>" and "<address|text>" are not theirs to send.
                return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

            own_link = f"<{server_url}|View Full Dashboard>"
            payload = {
                "channel": slack_config.get('channel', '#network-alerts'),
                "username": slack_config.get('username', 'NFA Bot'),
                "icon_emoji": slack_config.get('icon_emoji', ':warning:'),
                "attachments": [{
                    "color": color,
                    "title": plain(title),
                    "text": plain(message).replace(plain(own_link), own_link),
                    "fields": [
                        {"title": "Device", "value": plain("Fabric" if device == "_fabric" else device), "short": True},
                        {"title": "Time", "value": timestamp, "short": True}
                    ],
                    "actions": actions
                }]
            }
            
            response = self._post_to_slack(slack_config['webhook'], payload)
            if 200 <= response.status_code < 300:
                print(f"Slack alert sent: {title}")
                return True
            else:
                print(f"❌ Slack alert failed: {response.status_code}")
                return False
                
        except Exception as e:
            # The text of a requests exception contains the webhook URL, a
            # secret, and this output lands in the Setup run log.
            print(f"❌ Slack notification error: {type(e).__name__}")
            return False
    
    def check_hardware_alerts(self, device):
        """Check hardware-related alerts (CPU temp, fans, memory, etc.)"""
        if not self.config.get('alert_types', {}).get('hardware_alerts', True):
            return
            
        hardware_file = self.monitor_results / "hardware-data" / f"{device}_hardware.txt"
        if not hardware_file.exists():
            return

        # Same stable/pipeline-window read as check_system_alerts: this alert
        # must never grade a sample from another (older or racing) collection.
        run_manifest = getattr(self, "run_manifest", None)
        try:
            hardware_data = read_stable_pipeline_file(
                hardware_file, run_manifest
            )
        except (OSError, OverflowError, RuntimeError, TypeError, ValueError) as exc:
            print(
                f"    ❌ Hardware data for {device} is not from the current "
                f"stable pipeline: {exc}"
            )
            self.had_error = True
            return
        
        thresholds = self.config.get('thresholds', {}).get('hardware', {})

        self.check_power_supply_alert(device, supply_bays.loud(parse_platform_environment(hardware_data, self._empty_bays_of(device))))
        
        self._check_hardware_metrics(device, hardware_data, thresholds)
        self.check_fan_alert(device, hardware_data, thresholds)
        self.check_component_alert(device, parse_sensor_alarms(hardware_data), 'sensor_alarm',
                                   (('sensor', 'sensors'),), 'Switch Sensor', 'Switch Sensors Recovered')

    # A sensor, PSU or fan that disappeared can never be read as good again.
    # One sample without it can be a failed read; after this many complete
    # samples in a row it was removed or renamed. The time limit is for a
    # device whose samples stay incomplete.
    PART_GONE_SAMPLES = 3
    PART_GONE_SECONDS = 24 * 3600

    def _parts_gone(self, device, alert_type, waiting, unlisted=()):
        """Which parts of an open alert no longer have to be waited for.

        ``waiting`` names the parts that failed and that this sample does not
        show as good; ``unlisted`` those a complete sample does not list.
        """
        marker = self._alert_marker_file(device, alert_type, "unseen")
        if not waiting:
            try:
                marker.unlink(missing_ok=True)
            except OSError as exc:
                print(f"❌ Error clearing {alert_type} parts: {exc}")
                self.had_error = True
            return set()
        try:
            seen = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            seen = {}
        seen = seen if isinstance(seen, dict) else {}
        try:
            sample = (self.monitor_results / "hardware-data"
                      / f"{device}_hardware.txt").stat().st_mtime_ns
        except OSError:
            sample = None
        now = time.time()
        gone, open_parts = set(), {}
        for part in sorted(waiting):
            try:
                since, count, last = seen[part]
                since, count = float(since), int(count)
            except (KeyError, TypeError, ValueError):
                since, count, last = now, 0, None
            # Alerts can be evaluated again without a new collection.
            if part in unlisted and last != sample:
                count, last = count + 1, sample
            if count >= self.PART_GONE_SAMPLES or now - since >= self.PART_GONE_SECONDS:
                gone.add(part)
            else:
                open_parts[part] = [since, count, last]
        if open_parts != seen:
            self._atomic_write_state(marker, json.dumps(open_parts))
        return gone

    def _page_grades(self, device):
        """The Warning and Critical values of a switch on the Hardware page.

        One at its limit keeps its grade there until it is clearly inside it.
        The alerts take the same rule from the same grades, or they would tell
        another story than the page.
        """
        if self._hardware_grades is None:
            try:
                history = json.loads((self.monitor_results / "hardware_history.json").read_text(encoding="utf-8"))
                self._hardware_grades = {name: last_grades(entries) for name, entries in history["hardware_history"].items()}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self._hardware_grades = {}      # no report yet: every value by its limits alone
        return self._hardware_grades.get(device, {})

    def _critical_bypass_transition(self, device, key, state):
        """Keep a downgraded incident open until OK and re-arm its next escalation."""
        if state == "CRITICAL":
            return True
        last = self.get_alert_state(device, key)
        if state == "WARNING" and last == "CRITICAL":
            # The warning belongs in the summary. Only an existing incident
            # needs a recovery later, never a warning seen on its own.
            self.record_state_without_delivery(device, key, state)
        return state == "OK" and (last in ("WARNING", "CRITICAL")
                                  or self._unconfirmed_incident(device, key))

    def _check_hardware_metrics(self, device, hardware_data, thresholds, bypass=None):
        cpu_cores = {}
        partial = set()
        cpu, asic = self._extract_hardware_temperatures(
            hardware_data, cpu_cores=cpu_cores, partial=partial)
        send_recovery = self.config.get('frequency', {}).get('send_recovery', True)
        samples = [
            ("cpu_temp", cpu, "CPU", "Temperature", "°C"),
            ("asic_temp", asic, "ASIC", "Temperature", "°C"),
        ]
        if bypass is None:
            samples.append(("memory_usage", parse_memory_usage(hardware_data), "Memory", "Usage", "%"))
        for key, value, label, metric, unit in samples:
            if value is None or (bypass is not None and key + "_critical" not in bypass):
                continue
            _, warning, critical = metric_thresholds(thresholds, key)
            state = "CRITICAL" if value >= critical else "WARNING" if value >= warning else "OK"
            on_page = {"cpu_temp": "cpu_temp_c", "asic_temp": "asic_temp_c", "memory_usage": "memory_percent"}[key]
            held = held_grade(state, self._page_grades(device).get(on_page), value, warning, critical)
            near, state = "" if held == state else "still near the ", held
            unconfirmed = (key in partial and self._state_severity_rank(state)
                           < self._state_severity_rank(self.get_alert_state(device, key)))
            if key != "cpu_temp" and not self._parts_gone(
                    device, key, {key} if unconfirmed else set()) and unconfirmed:
                continue
            not_reported = set()
            if key == "cpu_temp" and self._slack_enabled():
                # A valid cooler sibling does not prove that the hot sensor
                # was rechecked. Keep its ID until a positive reading returns.
                open_state = self.get_alert_state(device, key)
                prior = self.get_alert_state(device, "cpu_fault_cores")
                missing = set()
                if open_state in {"CRITICAL", "WARNING"} and prior not in {"", "UNKNOWN"}:
                    observed = cpu_cores.keys() - partial
                    # A pre-upgrade incident only knew the core number.
                    # New incidents store the adapter as well. Seeing a
                    # still-hot sibling keeps the scoped incident active.
                    observed.update(name.rsplit("/", 1)[1] for name in cpu_cores
                                    if "/" in name and name not in partial)
                    missing = set(prior.split(",")) - observed
                complete = not re.search(
                    r"^__NFA_HARDWARE_SOURCE_STATUS__:(?:PLATFORM_ENVIRONMENT|SENSORS):ERROR",
                    hardware_data, re.M)
                not_reported = self._parts_gone(
                    device, key, missing, missing if complete else ())
                missing -= not_reported
                hot = {core for core, temp in cpu_cores.items() if state != "OK" and temp >= min(warning, value)}
                recorded = ",".join(sorted(missing | hot))
                if (recorded or prior != "UNKNOWN") and recorded != prior:
                    self.set_alert_state(device, "cpu_fault_cores", recorded)
                if missing and self._state_severity_rank(state) < self._state_severity_rank(open_state):
                    continue
            last = self.get_alert_state(device, key)
            # Where only "critical" goes out at once, a warning that comes and goes does not hold back its end
            news, told_now = self._value_news(device, key, state if bypass is None or state == "CRITICAL" else "OK", last)
            if bypass is not None and not self._critical_bypass_transition(device, key, state):
                continue
            if state == "OK" and not send_recovery:
                self.record_state_without_delivery(device, key, state)
                continue
            if state != "OK" and not news and self._nothing_new(device, key, state, last):
                continue
            if not self.should_send_alert(device, key, state, news=bool(news)):
                continue
            name = f"{label} {metric}"
            if state == "OK":
                title, detail = f"{name} Recovered", "back to normal"
                if not_reported:
                    detail += "; no longer reported: " + ", ".join(
                        re.sub(r"(^|/)(\d+)$", r"\1core \2", core)
                        for core in sorted(not_reported))
            else:
                level, threshold = ("Critical", critical) if state == "CRITICAL" else ("High", warning)
                icon = "" if unit == "%" else ("🔥 " if state == "CRITICAL" else "⚠️ ")
                title, detail = f"{icon}{level} {name}", f"{near}threshold: {threshold:g}{unit}"
            self.send_stateful_notification(
                title, f"{label} {metric.lower()}: {value:.1f}{unit} ({detail})",
                "RECOVERED" if state == "OK" else state, device, key, state, after=told_now,
            )

    def _value_news(self, device, key, state, last):
        """_news of a value, which has no names: it is at a limit, or not."""
        named = lambda state: {"": int(self._state_severity_rank(state))} if self._state_severity_rank(state) else {}
        return self._news(device, key, named(state), named(last))

    def check_power_supply_alert(self, device, power):
        self.check_component_alert(device, power, 'power_supply',
                                   (('psu', 'psus'), ('redundancy', 'redundancy'), ('led', 'leds')),
                                   'Power Supply / Redundancy', 'Power Supplies Recovered')

    def _empty_bays_of(self, device):
        """The bays for a power supply that are empty on purpose, as the Hardware page of this scan has them."""
        if self._bays is None:
            self._bays = supply_bays.EmptyBays(supply_bays.read(self.monitor_results), self.script_dir / "tracking.yaml")
        return self._bays.of(device)

    _bays = None

    def check_fan_alert(self, device, hardware_data, thresholds):
        fans = supply_bays.loud(evaluate_fan_health(hardware_data, thresholds, self._empty_bays_of(device)))
        self.check_component_alert(device, fans, 'fan_speed', (('fan', 'fans'),),
                                   'Fan State / Speed', 'Fans Recovered')

    def check_component_alert(self, device, evidence, alert_type, row_keys, title_prefix,
                              recovery_title, critical_only=False):
        """Notify state changes without clearing faults on missing components."""
        grade = evidence['grade']
        if grade == 'GOOD':
            grade = 'EXCELLENT'  # Both are below the notification threshold.
        previous = self.get_alert_state(device, alert_type)
        failed = set()
        if previous and previous not in ('OK', 'UNKNOWN', 'WARNING', 'CRITICAL'):
            try:
                failed = {tuple(item) for item in json.loads(previous.split(':', 1)[1])}
            except (IndexError, TypeError, ValueError):
                # An unreadable state used to end the check here, for good:
                # nothing ever rewrote it. Start over as if nothing had been
                # reported; the next verdict replaces the state.
                print(f"    ⚠️ Unreadable {alert_type} alert state for {device}; starting over")
                previous, failed = 'UNKNOWN', set()
        observed = {(kind, row['name']) for kind, key in row_keys for row in evidence[key]}
        failing = {(item['kind'], item['name']) for item in evidence['issues']}
        # Parts that neither fail in this sample nor read as good in a
        # complete one, until they turn out not to exist any more.
        waiting = {' '.join(part) for part in
                   failed - failing - (observed if evidence['complete'] else set())}
        unread = {f"{kind} {row['name']}" for kind, _ in row_keys for row in evidence.get('unread', ())}
        gone = self._parts_gone(
            device, alert_type, waiting, waiting - unread if evidence['complete'] else ())
        failed = {part for part in failed if ' '.join(part) not in gone}
        if grade not in ('EXCELLENT', 'WARNING', 'CRITICAL'):
            # Missing/unknown readings cannot clear an existing fault. After
            # a day without any there is no fault to go on waiting for.
            if gone and not failed:
                self._alert_marker_file(device, alert_type, "known").unlink(missing_ok=True)
                self.record_state_without_delivery(device, alert_type, 'OK')
            return
        rechecked = evidence['complete'] and failed.issubset(observed)
        message = evidence['summary']
        if grade == 'EXCELLENT':
            # Every previously failed component must still be observed in a
            # complete successful sample before reporting recovery.
            if not rechecked:
                return
            if ((previous in (None, '', 'UNKNOWN')
                    and not self._unconfirmed_incident(device, alert_type))
                    or not self.config.get('frequency', {}).get('send_recovery', True)):
                self._news(device, alert_type, {})      # what comes back within the hour is known (_remember)
                self.record_state_without_delivery(device, alert_type, 'OK')
                return
            if gone:
                message += '; no longer reported: ' + ', '.join(
                    part.split(' ', 1)[1] for part in sorted(gone))
            state, severity, title = 'OK', 'RECOVERED', recovery_title
        else:
            # Retain component identity: a new component fault at the same severity
            # is a meaningful change, while an identical repeat stays quiet.
            components = set(failing)
            if failed and not rechecked:
                # A partial warning must not forget an earlier critical component
                # failure, even if it reports a different affected component.
                components.update(failed)
                if self._state_severity_rank(previous) > self._state_severity_rank(grade):
                    grade = previous.split(':', 1)[0]
                message += '; previous fault not fully rechecked: ' + ', '.join(
                    name for _, name in sorted(failed))
            state = grade + ':' + json.dumps(sorted(components), separators=(',', ':'))
            severity, title = grade, title_prefix + ' ' + grade.title()
        rank = self._state_severity_rank
        grades = {(item['kind'], item['name']): rank(item.get('severity') or grade) for item in evidence['issues']}
        if critical_only and state.startswith('CRITICAL') and 2 in grades.values():
            # The state is what was told, and that a part is only near its limit is not told here
            components = {part for part in components if grades.get(part, 2) > 1}
            state = grade + ':' + json.dumps(sorted(components), separators=(',', ':'))
        parts = {} if state == 'OK' else {' '.join(part): int(grades.get(part, rank(grade))) for part in components}
        news, told_now = self._news(
            device, alert_type, {name: level for name, level in parts.items() if level > 1 or not critical_only},
            {' '.join(part): int(min(rank(previous), grades.get(part, 2))) for part in failed},
            set() if state == 'OK' else {' '.join(part) for part in components - failing})
        if critical_only and evidence["grade"] == "WARNING":
            # Only a complete recheck can downgrade a previously critical fan.
            if rechecked and previous.startswith("CRITICAL"):
                self.record_state_without_delivery(device, alert_type, state)
            return
        if state != 'OK' and not news:
            if (failed <= components or critical_only and rank(previous) < 2) and rank(state) >= rank(previous):
                # The same, or one that was told is back
                self.set_alert_state(device, alert_type, state)
                return
            if self._end_waits(device, alert_type, state if rank(state) < rank(previous) else 'OK'):
                return
        if self.should_send_alert(device, alert_type, state, news=bool(news)):
            self.send_stateful_notification(
                title, message, severity, device, alert_type, state, after=told_now)

    _own_verdicts = None

    def _own_verdict(self, device, hardware_data):
        """What the switch says of its own health, with what the Hardware page knows of the scan before."""
        if self._own_verdicts is None:
            try:
                self._own_verdicts = json.loads((self.monitor_results / "own-verdicts.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._own_verdicts = {}
        return judge_own_verdict(hardware_data, self._own_verdicts.get(device))

    def check_system_alerts(self, device):
        """Check system metrics that are collected with hardware telemetry."""
        if not self.config.get('alert_types', {}).get('system_alerts', True):
            return

        hardware_file = (
            self.monitor_results / "hardware-data" / f"{device}_hardware.txt"
        )
        run_manifest = getattr(self, "run_manifest", None)
        # UNREACHABLE devices deliberately have their old raw artifacts
        # removed by monitor.sh. Availability/assets alerts own that state; a
        # file that is absent from the outset is therefore not a system-load
        # collection error. If a file disappears after this check, the stable
        # reader below still treats that read race as a fail-closed error.
        if not hardware_file.exists():
            return
        try:
            hardware_data = read_stable_pipeline_file(
                hardware_file, run_manifest
            )
        except (OSError, OverflowError, RuntimeError, TypeError, ValueError) as exc:
            print(
                f"    ❌ System data for {device} is not from the current "
                f"stable pipeline: {exc}"
            )
            self.had_error = True
            return

        disks = {name.partition(" ")[2]: grade for name, grade in self._page_grades(device).items()
                 if name.startswith("disk ")}
        self.check_component_alert(device, parse_upkeep(hardware_data, disks), 'upkeep',
                                   (('disk', 'disks'), ('clock', 'clocks')),
                                   'Switch Disk or Clock', 'Switch Disk and Clock Recovered')
        self.check_component_alert(device, parse_services(hardware_data), 'services', (('service', 'services'),),
                                   'Switch Service', 'Switch Services Recovered')
        self.check_component_alert(device, self._own_verdict(device, hardware_data), 'own_verdict', (('verdict', 'verdicts'),),
                                   'Switch Health', 'Switch Health Recovered')

        # Grade and notify on the same normalized 5-minute load used by the
        # hardware report. Absolute load is retained only as message context.
        parsed_load = parse_load_per_core(hardware_data)
        if parsed_load is None:
            return
        load_per_core, raw_load, cpu_cores = parsed_load
        thresholds = self.config.get('thresholds', {}).get('hardware', {})
        load_warning, load_critical = resolve_load_per_core_thresholds(
            thresholds
        )
        if load_per_core >= load_critical:
            current_state = "CRITICAL"
        elif load_per_core >= load_warning:
            current_state = "WARNING"
        else:
            current_state = "OK"
        held = held_grade(current_state, self._page_grades(device).get("load_per_core"),
                          load_per_core, load_warning, load_critical, 0.1)
        near, current_state = "" if held == current_state else "still near the ", held

        alert_type = "cpu_load_per_core"
        last_state = self.get_alert_state(device, alert_type)
        if current_state == "OK" and last_state == "UNKNOWN":
            # This alert type is new. Establish a healthy baseline silently so
            # an upgrade cannot emit one false recovery per inventory device.
            self.record_state_without_delivery(device, alert_type, current_state)
            return

        news, told_now = self._value_news(device, alert_type, current_state, last_state)
        send_recovery = self.config.get('frequency', {}).get(
            'send_recovery', True
        )
        if current_state == "OK" and not send_recovery:
            self.record_state_without_delivery(device, alert_type, current_state)
            return
        if current_state != "OK" and not news and self._nothing_new(device, alert_type, current_state, last_state):
            return
        if not self.should_send_alert(device, alert_type, current_state, news=bool(news)):
            return

        load_context = (
            f"5-minute load per core: {load_per_core:.2f} "
            f"(raw load {raw_load:.2f} / {cpu_cores} cores)"
        )
        if current_state == "CRITICAL":
            self.send_stateful_notification(
                "🔥 Critical CPU Load",
                f"{load_context}; {near}critical threshold: {load_critical:g}/core",
                "CRITICAL", device, alert_type, current_state, after=told_now
            )
        elif current_state == "WARNING":
            self.send_stateful_notification(
                "⚠️ High CPU Load",
                f"{load_context}; {near}warning threshold: {load_warning:g}/core",
                "WARNING", device, alert_type, current_state, after=told_now
            )
        else:
            self.send_stateful_notification(
                "CPU Load Recovered",
                f"{load_context}; back below {load_warning:g}/core",
                "RECOVERED", device, alert_type, current_state, after=told_now
            )

    def _watchdog_events_with_retry(self, device, key, kind):
        """Retry undelivered events even after the collector advances its clock.

        "Run Analysis" on the Hardware page records events too, but sends no
        alerts. What was recorded after the sample this step looked at last
        is still news. The marker keeps both ends of that interval: looking
        at the same sample again has to give the same answer.
        """
        marker = self._alert_marker_file(device, key, "seen")
        try:
            since, seen = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            since = seen = None
        host_state = (self._load_system_watchdog()[0] or {}).get(device)
        sample = (host_state.get("sample_ts", host_state.get("wall_ts"))
                  if isinstance(host_state, dict) else None)
        new_sample = sample != seen
        if new_sample:
            since = seen
        events = self.get_device_watchdog_events(device, kind, since=since)
        if events is None:
            return None
        if new_sample:
            self._atomic_write_state(marker, json.dumps([since, sample]))
        pending = self._alert_marker_file(device, key, 'pending')
        try:
            saved = json.loads(pending.read_text(encoding='utf-8'))
            if not isinstance(saved, list) or any(
                    not isinstance(row, dict) or row.get("kind") != kind
                    for row in saved):
                raise ValueError("invalid pending watchdog events")
        except FileNotFoundError:
            saved = []
        except (OSError, ValueError) as exc:
            print(f"Could not read pending {key} for {device}: {exc}")
            self.had_error = True
            return None
        for event in events:
            if event.get('kind') == kind and event not in saved:
                saved.append(event)
        return saved

    def _deliver_watchdog_alert(self, device, key, events, severity, title, message):
        """A webhook failure must not turn the next clean poll into a recovery."""
        state = severity if events else 'OK'
        previous = self.get_alert_state(device, key)
        if key == 'service_restart':
            units = {str(event.get("unit")) for event in events}
            if ':' in previous:
                host = self._watchdog_hosts[device]
                try:
                    open_units = set(json.loads(previous.split(':', 1)[1]))
                    compared = host.get("services_compared", host.get("services", {}))
                    waiting = open_units.difference(compared) - units
                    units.update(waiting - self._parts_gone(device, key, waiting, waiting))
                except (TypeError, ValueError):
                    self.had_error = True
                    return
            if units:
                # A restart of another service cannot resolve an unobserved
                # one. Remember verified recoveries even on staggered polls.
                if not events:
                    state = previous.split(':', 1)[0]
                state += ":" + json.dumps(sorted(units), separators=(',', ':'))
                if not events:
                    if previous != state:
                        self.set_alert_state(device, key, state)
                    return
        if not events and (previous == 'UNKNOWN' or
                           not self.config.get('frequency', {}).get('send_recovery', True)):
            self.record_state_without_delivery(device, key, state)
            return
        if not self.should_send_alert(device, key, state):
            # A different unit can restart during the rate limit. Keep its
            # one-shot event until the next allowed delivery.
            if (events and self._slack_enabled() and
                    (previous != state or self._alert_marker_file(
                        device, key, "rearmed").is_file())):
                self._atomic_write_state(
                    self._alert_marker_file(device, key, 'pending'), json.dumps(events))
            return
        pending = self._alert_marker_file(device, key, 'pending')

        def keep_events(delivered):
            if not delivered:
                self._atomic_write_state(pending, json.dumps(events))
                return
            try:
                pending.unlink(missing_ok=True)
            except OSError as exc:
                print(f"Could not clear pending {key} for {device}: {exc}")
                self.had_error = True

        self.send_stateful_notification(
            title, message, severity, device, key, state, keep_events if events else None)

    # systemd: "lldpd.service: Failed with result 'core-dump'."
    ENDED = {"core-dump": "crashed", "watchdog": "hung", "oom-kill": "out of memory", "signal": "killed", "exit-code": "ended with an error"}

    def _why_restarted(self, device, unit):
        """" (crashed; a cl-support is on the switch)", as far as the log of the last three hours says it."""
        try:
            text = (self.monitor_results / "log-data" / f"{device}_logs.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        results = re.findall(rf"\b{re.escape(unit)}: Failed with result '([a-z-]+)'", text)
        said = [self.ENDED[results[-1]]] if results and results[-1] in self.ENDED else []
        # Cumulus collects one at the first failure of a service, and says at the next ones that it has it
        if re.search(rf"\b{re.escape(unit.removesuffix('.service'))}(?:\[\d+\])?: service (?:failed|missed|restarted)[^\n]*cl-support", text, re.I):
            said.append("a cl-support is on the switch")
        return f" ({'; '.join(said)})" if said else ""

    def check_system_watchdog_alerts(self, device, only_types=None):
        """Reboot and service events normally last one collection cycle."""
        if not self.config.get('alert_types', {}).get('system_alerts', True):
            return
        if only_types is None or "device_reboot" in only_types:
            reboots = self._watchdog_events_with_retry(device, "device_reboot", "reboot")
            if reboots:
                try:
                    minutes = int(float(reboots[-1].get("uptime_seconds") or 0) // 60)
                except (TypeError, ValueError, OverflowError):
                    minutes = 0
                self._deliver_watchdog_alert(
                    device, "device_reboot", reboots, "WARNING", "⚠️ Device Rebooted",
                    f"Device rebooted (uptime {minutes}m); counter resets expected "
                    "(carrier/BGP/service baselines)")
            elif reboots is not None:
                self._deliver_watchdog_alert(
                    device, "device_reboot", [], "RECOVERED", "Device Uptime Normal",
                    "No reboot detected in the current cycle")

        if only_types is not None and "service_restart" not in only_types:
            return
        events = self._watchdog_events_with_retry(
            device, "service_restart", "service-restart")
        if events is None:
            return
        critical, warnings = [], []
        for event in events:
            unit = str(event.get("unit") or "?")
            try:
                count = int(event.get("count") or 0)
            except (TypeError, ValueError):
                count = 0
            if count <= 0:
                continue
            labels = critical if unit in ("frr.service", "switchd.service") else warnings
            labels.append(f"{unit} x{count}" + self._why_restarted(device, unit))
        if critical or warnings:
            self._deliver_watchdog_alert(
                device, "service_restart", events,
                "CRITICAL" if critical else "WARNING",
                "🔥 Critical Service Restart" if critical else "⚠️ Service Restart",
                "Service restarts detected: " + ", ".join(critical + warnings))
        else:
            self._deliver_watchdog_alert(
                device, "service_restart", [], "RECOVERED", "Services Stable",
                "No service restarts in the current cycle")

    def check_network_alerts(self, device):
        """Check network-related alerts (BGP, flaps, BER and optical)."""
        if not self.config.get('alert_types', {}).get('network_alerts', True):
            return
            
        # Check BGP status
        processed_bgp_status = self.get_device_bgp_status(device)
        if processed_bgp_status == "retired":
            self.record_state_without_delivery(device, "bgp_neighbors", "OK")
        elif processed_bgp_status in {"stale", "unknown"}:
            print(
                f"    ⚠️ Skipping BGP neighbor state for {device}: "
                f"collection is {processed_bgp_status}"
            )
        elif processed_bgp_status in {"warning", "critical"}:
            current_state = processed_bgp_status.upper()
            due, named = self._bgp_message_due(device, current_state)
            if due:
                self.send_stateful_notification(
                    ("BGP Neighbors Down" if current_state == "CRITICAL"
                     else "BGP Neighbor Warning"),
                    self._bgp_neighbors_text(device, current_state),
                    current_state, device, "bgp_neighbors", current_state, after=named
                )
        elif processed_bgp_status == "established":
            current_state = "OK"
            self._news(device, "bgp_neighbors", {})
            send_recovery = self.config.get('frequency', {}).get('send_recovery', True)
            if not send_recovery:
                self.record_state_without_delivery(device, "bgp_neighbors", current_state)
            elif self.should_send_alert(device, "bgp_neighbors", current_state):
                silent = self._silent_text(device, over=True)
                self.send_stateful_notification(
                    "BGP Neighbors Recovered",
                    "All BGP neighbors established" + (f". After a week no longer counted: no prefixes from {silent}" if silent else "")
                    + self._not_up_yet_text(device),
                    "RECOVERED", device, "bgp_neighbors", current_state
                )

        # A session that dropped and re-established BETWEEN samples looks
        # Established at both reads; only the analyzer's counter/uptime flap
        # events make it visible.
        self._check_bgp_session_flaps_alert(device)

        # A session can stay Established while its peer floods route churn;
        # only the analyzer's msgRcvd inflow rate makes that visible.
        bgp_storm_rates = self.get_device_bgp_update_storms(
            device, window_seconds=3600
        )
        if bgp_storm_rates is not None:
            high_storm_sessions = []
            critical_storm_sessions = []
            affected = {"warning": set(), "critical": set()}

            thresholds = self.config.get('thresholds', {}).get('network', {})
            limits = bgp_thresholds.resolve(thresholds)

            for session, rate in sorted(bgp_storm_rates.items()):
                grade = bgp_thresholds.grade(limits, "bgp_update_storm", rate)
                if grade == "critical":
                    critical_storm_sessions.append(f"{session}: {rate:g}/min above quiet")
                elif grade == "warning":
                    high_storm_sessions.append(f"{session}: {rate:g}/min above quiet")
                else:
                    continue
                affected[grade].add(session)

            if critical_storm_sessions:
                current_state = "CRITICAL"
            elif high_storm_sessions:
                current_state = "WARNING"
            else:
                current_state = "OK"

            send_recovery = self.config.get('frequency', {}).get('send_recovery', True)
            can_close, unmeasured = self._track_bgp_incident(
                device, "bgp_update_storm", "storms", affected)
            if current_state == "WARNING" and unmeasured:
                current_state = "CRITICAL"
                critical_storm_sessions.extend([
                    f"last critical, not rechecked: {', '.join(sorted(unmeasured))}",
                    f"warning: {', '.join(high_storm_sessions)}",
                ])
            quiet, news, told_now = self._bgp_incident_news(device, "bgp_update_storm", affected, unmeasured, current_state)
            if current_state == "OK" and not can_close:
                pass  # Older rates below a custom threshold cannot prove recovery.
            elif current_state == "OK" and not send_recovery:
                self.record_state_without_delivery(
                    device, "bgp_update_storm", current_state)
            elif not quiet and self.should_send_alert(device, "bgp_update_storm", current_state, news=news):
                if current_state == "CRITICAL":
                    self.send_stateful_notification(
                        f"⚡ Critical BGP Update Storm",
                        f"Sessions with UPDATE floods: {', '.join(critical_storm_sessions)}" + self._beside(high_storm_sessions, unmeasured and not affected["critical"]),
                        "CRITICAL", device, "bgp_update_storm", current_state, after=told_now
                    )
                elif current_state == "WARNING":
                    self.send_stateful_notification(
                        f"⚠️ BGP Update Storm",
                        f"Sessions with high update rates: {', '.join(high_storm_sessions)}",
                        "WARNING", device, "bgp_update_storm", current_state, after=told_now
                    )
                elif current_state == "OK":
                    self.send_stateful_notification(
                        f"BGP Update Rates Normal",
                        "Affected sessions are below the update storm thresholds",
                        "RECOVERED", device, "bgp_update_storm", current_state
                    )

        # carrier_changes is cumulative. Use the analyzer's timestamped deltas
        # rather than counting lines in the raw snapshot.
        flap_counts = self.get_device_flap_counts(device, window_seconds=3600, precise_rate=True)
        if flap_counts is not None:
            high_flap_interfaces = []
            critical_flap_interfaces = []
            
            thresholds = self.config.get('thresholds', {}).get('network', {})
            try:
                flap_warning, flap_critical = bgp_thresholds.link_flap_limits(thresholds)
            except (OverflowError, TypeError, ValueError):
                print("    ❌ Invalid link-flap thresholds; using 10/20")
                self.had_error = True
                flap_warning, flap_critical = 10, 20
            
            # A threshold of 0 switches that grade off, as on the Flap page;
            # read as "at least 0 flaps" it alerted on every port.
            # A port that kept flapping through the day is a warning
            # whatever its last hour was, as on the Flap page.
            day_warnings = self.get_device_flap_day_warnings(device) or {}
            affected_ports = []
            critical_ports = []
            for interface, flap_count in sorted(flap_counts.items()):
                if flap_critical > 0 and flap_count >= flap_critical:
                    critical_flap_interfaces.append(f"{interface}: {flap_count:g}")
                    critical_ports.append(interface)
                elif flap_warning > 0 and flap_count >= flap_warning:
                    high_flap_interfaces.append(f"{interface}: {flap_count:g}")
                elif interface in day_warnings:
                    high_flap_interfaces.append(
                        f"{interface}: {day_warnings[interface]} in 24 hours")
                else:
                    continue
                affected_ports.append(interface)
            
            if critical_flap_interfaces:
                current_state = "CRITICAL"
            elif high_flap_interfaces:
                current_state = "WARNING"
            else:
                current_state = "OK"
            
            send_recovery = self.config.get('frequency', {}).get('send_recovery', True)
            # A port that flaps now and then is one fault (_news)
            last = self.get_alert_state(device, "link_flaps")
            before = self._flap_incident_ports(device) or set() if self._state_severity_rank(last) else set()
            items = {**dict.fromkeys(affected_ports, 1), **dict.fromkeys(critical_ports, 2)}
            told = None if self._alert_marker_file(device, "link_flaps", "known").is_file() else dict.fromkeys(before, int(self._state_severity_rank(last))) or None
            news, told_now = self._news(device, "link_flaps", items, told, before - flap_counts.keys())
            if not self._accept_flap_observation(
                    device, current_state, critical_ports or affected_ports, flap_counts):
                # Retained events age out even when the port has not been
                # measured. This cannot prove a downgrade or recovery.
                pass
            elif current_state == "OK" and (
                    not send_recovery or self._flap_incident_retired(device, flap_counts)):
                self.record_state_without_delivery(device, "link_flaps", current_state)
            elif items and not news and self._nothing_new(device, "link_flaps", current_state, last):
                pass
            elif self.should_send_alert(device, "link_flaps", current_state, news=bool(news)):
                if current_state == "CRITICAL":
                    self.send_stateful_notification(
                        f"⚡ Critical Link Flapping",
                        f"Interfaces with excessive flaps: {', '.join(critical_flap_interfaces)}" + self._beside(high_flap_interfaces),
                        "CRITICAL", device, "link_flaps", current_state, after=told_now
                    )
                elif current_state == "WARNING":
                    self.send_stateful_notification(
                        f"⚠️ High Link Flapping",
                        f"Interfaces with high flaps: {', '.join(high_flap_interfaces)}",
                        "WARNING", device, "link_flaps", current_state, after=told_now
                    )
                elif current_state == "OK":
                    self.send_stateful_notification(
                        f"Link Flaps Stabilized",
                        f"All interfaces stable",
                        "RECOVERED", device, "link_flaps", current_state
                    )

        self.check_processed_network_alerts(device)

    @staticmethod
    def _optical_base_condition(health_values):
        """The persistent condition a degradation is reported next to.

        Link down outranks unreadable diagnostics, which outrank an
        unplugged module: the order of the device grade.
        """
        health_values = set(health_values)
        return next(
            (condition for condition in ("down", "unknown", "unplugged")
             if condition in health_values), None
        )

    def _notify_processed_health(self, device, alert_type, label, status,
                                 ports=None, idle_ports=0, symbol_ports=0, faults=None):
        """Deliver one stateful alert from an analyzer's per-device grade.

        ``ports`` maps each port of the device to its health behind an
        optical grade, when the caller knows it. ``idle_ports`` is the
        number of ungraded idle ports behind a BER grade, ``symbol_ports``
        that of the ports which have a few symbol errors, ``faults`` the
        {port: grade} of those that have more, now and at the last look.

        The ports with a warning or critical grade are named, and what comes
        and goes is told once (_news): each of them, and that some link is
        down, some module unplugged or unreadable.
        """
        normalized = str(status or "unknown").lower()
        if normalized == "not_applicable":
            return True
        if alert_type == "optical_health":
            retired = getattr(self, "_optical_retirements", {}).get(device)
            if retired and self._read_marker_time(device, alert_type, "retired") != retired:
                # Never combine a new module's fault with a retired incident,
                # even if this checker skipped all empty inventories.
                self._alert_marker_file(device, alert_type, "known").unlink(missing_ok=True)
                if not self.record_state_without_delivery(device, alert_type, "OK"):
                    return False
                marker = self._alert_marker_file(device, alert_type, "retired")
                if not self._atomic_write_state(marker, retired):
                    return False
        if alert_type == "optical_health" and normalized == "retired":
            # The last optic was replaced. No healthy reading was observed.
            self._alert_marker_file(device, alert_type, "known").unlink(missing_ok=True)
            return self.record_state_without_delivery(device, alert_type, "OK")
        ports = ports or {}
        # The persistent conditions; the gap takes "also " or "still " when
        # the condition is reported next to a degradation.
        conditions = {
            "down": "a monitored optical link is {}down",
            "unknown": "current diagnostics are {}incomplete or unknown",
            "unplugged": "an expected optical module is {}unplugged",
        }
        degradation, _, beside = normalized.partition("+")
        if normalized == "critical":
            state, severity = "CRITICAL", "CRITICAL"
            beside = self._optical_base_condition(ports.values())
            if beside:
                # CRITICAL outranks the other condition, but it is
                # remembered so that the end of the critical is not
                # reported as a new link-down, unreadable or unplugged port.
                state = f"CRITICAL+{beside.upper()}"
            title = f"{label} Critical"
            message = f"Processed {label} analysis reports a critical condition"
        elif degradation == "warnings" and beside in conditions:
            # A degrading port next to a link-down, unreadable or unplugged
            # one has a state of its own, so the warning is neither hidden
            # by that condition nor lost when it clears.
            state, severity = f"WARNINGS+{beside.upper()}", "WARNING"
            title = f"{label} Warning"
            message = (
                f"Processed {label} analysis reports a warning condition; "
                + conditions[beside].format("also ")
            )
        elif normalized in {"warning", "warnings", "down", "unplugged", "unknown"}:
            state = "WARNING_UNKNOWN" if normalized == "unknown" else normalized.upper()
            severity = "WARNING"
            title = f"{label} Warning"
            message = f"Processed {label} analysis reports " + (
                conditions[normalized].format("")
                if normalized in conditions else "a warning condition"
            )
        elif normalized in {"excellent", "good", "ok"}:
            state, severity = "OK", "RECOVERED"
            title = f"{label} Recovered"
            message = f"Processed {label} analysis is healthy"
            notes = []
            if symbol_ports:
                notes.append(f"{symbol_ports} {'port has' if symbol_ports == 1 else 'ports have'} a few symbol errors")
            if idle_ports:
                # A port that stopped carrying traffic (link down, unused)
                # is not graded: "healthy" would claim more than was
                # measured, most of all when the faulty port itself went
                # quiet.
                notes.append(
                    f"{idle_ports} idle "
                    f"{'port is' if idle_ports == 1 else 'ports are'} "
                    "not graded"
                )
            unused = self.__dict__.get("_optical_unused", {}).get(device) if alert_type == "optical_health" else None
            if unused:
                # One that has died before NFA kept a memory of it, and whose switch has started again since, is here as well
                notes.append(f"a module and no link, not in use: {', '.join(unused[:5])}" + (f" and {len(unused) - 5} more" if len(unused) > 5 else ""))
            if notes:
                message = (
                    f"Processed {label} analysis reports no {'other ' if symbol_ports else ''}warning or "
                    f"critical condition; " + "; ".join(notes)
                )
        else:
            state, severity = "WARNING_UNSUPPORTED", "WARNING"
            title = f"{label} Status Unknown"
            message = f"Processed {label} analysis returned an unsupported state"

        previous_state = self.get_alert_state(device, alert_type)
        if state == "OK" and previous_state == "UNKNOWN":
            return self.record_state_without_delivery(device, alert_type, state)
        recovery = state == "OK"
        name = state
        previous_name, _, previous_ports = previous_state.partition(":")
        missing = getattr(self, "_optical_missing", {}).get(device) if alert_type == "optical_health" else None
        if recovery and missing and previous_name == "UNPLUGGED":
            try:
                told_of = {name for name in json.loads(self._alert_marker_file(device, alert_type, "known").read_text())[1] if name.startswith("unplugged ")}
            except (OSError, ValueError, IndexError, TypeError):
                told_of = set()
            # Not beside one that somebody took out for good long ago: the module that was pulled today is back. An older version kept no names
            if not told_of or told_of & {"unplugged " + port.partition(":")[2] for port in missing}:
                return self.record_state_without_delivery(device, alert_type, state)
        previous_degradation, _, previous_beside = previous_name.partition("+")
        # A degraded state records its ports as [degraded, otherwise
        # impaired]. A count cannot tell a degradation that cleared from a
        # degrading port that went down, unreadable or unplugged itself, or
        # from one link returning while another one fails.
        try:
            was_degraded, was_impaired = map(set, json.loads(previous_ports))
        except (TypeError, ValueError):
            was_degraded = was_impaired = None
        healthy = {
            port for port, health in ports.items()
            if health in ("excellent", "good")
        }
        degraded = {
            port for port, health in ports.items()
            if health in ("warning", "critical")
        }
        impaired = set(ports) - healthy - degraded
        # A degraded port stays on record until it is seen healthy again.
        unresolved = (was_degraded or set()) - healthy - degraded
        pending = set()
        if alert_type == "optical_health":
            # An unreadable measurement can change the device grade to
            # WARNING_UNKNOWN or DOWN. Keep the affected identity across
            # that transition, including for pre-upgrade bare states.
            pending = getattr(self, "_optical_pending", {}).get(device, set())
            unresolved.update(pending - degraded)
        rank = int(self._state_severity_rank(previous_state))
        items, told = ({port: 2 if grade == "critical" else 1 for port, grade in graded.items()} for graded in faults or ({}, {}))
        dark = {}
        if ports:
            beside = self._optical_base_condition(ports.values())
            # A link that comes and goes must not stand for another one that goes dark after it, nor for a pulled module
            dark = {f"{health} {port}": 1 for port, health in ports.items() if beside and health in (beside, "down", "unplugged")}
            items = {**{port: 2 if ports[port] == "critical" else 1 for port in degraded}, **dark}
            # Before 0.1.87 a state told of its ports, or of none by name
            told = {name: min(grade, rank) for name, grade in items.items() if name not in degraded or was_degraded is None or name in was_degraded}
        news, told_now = set(), None

        def there(word, said=None):
            """The links that are dark and the modules that are pulled or unreadable, what nobody was told of first."""
            text = ""
            for condition in conditions:
                places = sorted((port for port in ports if f"{condition} {port}" in dark), key=lambda port: f"{condition} {port}" not in news)
                if places:
                    text += ("" if condition == said else "; " + conditions[condition].format(word)) + f" ({self._names_text(places, 8)})"
            return text

        if ports or faults:
            if not rank or self._alert_marker_file(device, alert_type, "known").is_file():
                told = None
            # What else is wrong beside a critical module can wait for an hour
            news, told_now = self._news(device, alert_type, {} if recovery else items, told, unresolved, () if recovery else dark,
                                        lasting=True, waits=severity == "CRITICAL")
            named = sorted(degraded if ports else items, key=lambda port: (port not in news, -items[port], port))
            if named:
                message = message.replace(" condition", " condition: " + self._names_text(
                    [f"{port} {'critical' if items[port] == 2 else 'warning'}" for port in named], 8), 1)
            if not recovery:
                message += there("also ", None if severity == "CRITICAL" else beside)
        if recovery and alert_type == "optical_health" and unresolved:
            faults = getattr(self, "_optical_pending_faults", {}).get(device, pending)
            if (pending and was_degraded and not unresolved & faults
                    and previous_degradation in ("WARNINGS", "CRITICAL")):
                # Every degraded port was measured healthy or is gone. Another
                # port without a reading keeps its own condition open, not
                # this incident: a later fault has to be a new alert.
                state = "WARNING_UNKNOWN:" + json.dumps(
                    [sorted(pending), []], separators=(",", ":"))
                if (unresolved - pending or not self.config.get('frequency', {}).get(
                        'send_recovery', True)):
                    return self.record_state_without_delivery(
                        device, alert_type, state)
                if not self.should_send_alert(device, alert_type, state):
                    return True
                cleared = (
                    "critical" if previous_degradation == "CRITICAL" else "warning"
                )
                return self.send_stateful_notification(
                    f"{label} {cleared.title()} Cleared",
                    f"Processed {label} analysis no longer reports a {cleared} "
                    "condition; " + conditions["unknown"].format("still "),
                    severity, device, alert_type, state
                )
            if pending:
                if not was_degraded:
                    # A pre-upgrade bare WARNING_UNKNOWN lost this identity.
                    # Restore it so a subsequent retirement is silent too.
                    return self.record_state_without_delivery(
                        device, alert_type, previous_name + ":" + json.dumps(
                            [sorted(pending), []], separators=(",", ":")))
                return True
            # A confirmed retirement ends an incident silently. Only a
            # measurement from the affected port may announce recovery.
            return self.record_state_without_delivery(device, alert_type, state)
        if pending or (ports and name.partition("+")[0] in ("WARNINGS", "CRITICAL")):
            state = name + ":" + json.dumps(
                [sorted(degraded | unresolved), sorted(impaired)],
                separators=(",", ":"),
            )
        if (name == previous_name
                or name.partition("+")[0] == previous_degradation == "CRITICAL"):
            # Only the ports behind the same state changed (or, under
            # CRITICAL, the other condition appeared, changed or went
            # away): keep the record current without a new alert.
            # A healthy period separates incidents even when the new
            # degradation is on different ports. Let should_send_alert
            # handle that transition and any pending delivery retries.
            if (state != previous_state and not news and not self._alert_marker_file(
                    device, alert_type, "rearmed").is_file()):
                return self.record_state_without_delivery(
                    device, alert_type, state
                )
        elif (normalized in conditions
                and previous_beside == normalized.upper()
                and was_degraded is not None and not unresolved
                and impaired <= was_impaired):
            # The degradation cleared while the other condition persists:
            # announce the recovery instead of repeating that condition's
            # warning. That is only true when every port that was degraded
            # is healthy again and no further port went down, unreadable or
            # unplugged; otherwise the plain warning below stands.
            cleared = (
                "critical" if previous_degradation == "CRITICAL" else "warning"
            )
            recovery = True
            severity = "RECOVERED"
            title = f"{label} {cleared.title()} Cleared"
            message = (
                f"Processed {label} analysis no longer reports a {cleared} "
                "condition; " + conditions[normalized].format("still ") + there("still ", normalized)
            )
        if recovery and not self.config.get('frequency', {}).get(
                'send_recovery', True):
            return self.record_state_without_delivery(device, alert_type, state)
        if told_now and state != "OK" and not news and (
                self._end_waits(device, alert_type) if recovery else items and self._nothing_new(device, alert_type, state, previous_state)):
            return True
        if told_now and not news and previous_beside and name == previous_degradation == "WARNINGS" and self._end_waits(device, alert_type):
            return True         # the weak port was told, and the dark one beside it comes and goes
        if not self.should_send_alert(device, alert_type, state, news=bool(news)):
            return True
        return self.send_stateful_notification(
            title, message, severity, device, alert_type, state, after=None if state == "OK" else told_now
        )

    def check_processed_network_alerts(self, device):
        """Evaluate BER and Optical domains in individual-alert mode."""
        if not self.config.get('alert_types', {}).get('network_alerts', True):
            return True
        ber = self.get_device_ber_status(device)
        scope = getattr(self, "_ber_scope", {}).get(device)
        if scope and self._slack_enabled():
            # The public BER state is a bare grade. Track the ports separately,
            # including new faults of the same grade while an alert is open.
            self._atomic_write_state(
                self._alert_marker_file(device, "ber_health", "ports"),
                json.dumps(scope, sort_keys=True))
        if (device in getattr(self, "_ber_retired", ()) and
                ber in ("ok", "good", "excellent")):
            results = [self.record_state_without_delivery(device, "ber_health", "OK")]
        else:
            results = [self._notify_processed_health(
                device, "ber_health", "BER", ber,
                idle_ports=getattr(self, "_ber_idle_ports", {}).get(device, 0),
                symbol_ports=getattr(self, "_ber_symbol_ports", {}).get(device, 0),
                faults=getattr(self, "_ber_faults", {}).get(device),
            )]
        run_manifest = getattr(self, "run_manifest", None)
        skipped = (
            set(run_manifest.get("skipped", []))
            if isinstance(run_manifest, dict) else set()
        )
        if "optical" not in skipped:
            optical_status = self.get_device_optical_status(device)
            results.append(self._notify_processed_health(
                device, "optical_health", "Optical", optical_status,
                ports=getattr(self, "_optical_port_health", {}).get(device),
            ))
        return all(result is not False for result in results)

    def _flap_incident_ports(self, device):
        marker = self._alert_marker_file(device, "link_flaps", "ports")
        try:
            affected = json.loads(marker.read_text())
            if not isinstance(affected, list) or not all(isinstance(i, str) for i in affected):
                raise ValueError("invalid flap incident port list")
            return set(affected)
        except FileNotFoundError:
            return set()
        except (OSError, ValueError, TypeError) as exc:
            print(f"    ⚠️ Could not verify flap incident ports: {exc}")
            self.had_error = True
            return None

    def _accept_flap_observation(self, device, state, affected, current):
        """Stage this observation independently of the last delivered incident."""
        self.__dict__.setdefault("_flap_incidents", {})[device] = set(affected)
        if state == "OK":
            return self._flap_device_coverage_current(device)
        if not self._slack_enabled():
            return True
        unavailable = getattr(self, "_flap_unavailable_devices", None)
        if unavailable is None or device in unavailable:
            previous = self._state_severity_rank(self.get_alert_state(device, "link_flaps"))
            if previous > self._state_severity_rank(state):
                return False
            if previous:
                ports = self._flap_incident_ports(device)
                if ports is None:
                    return True  # still allow delivery of a new critical fault
                self._flap_incidents[device].update(ports)
        else:
            ports = self._flap_incident_ports(device)
            if ports and ports.isdisjoint(current):
                # All previously notified ports have left the inventory.
                # Close silently before considering a different incident.
                if self._state_severity_rank(self.get_alert_state(device, "link_flaps")):
                    if not self.record_state_without_delivery(device, "link_flaps", "OK"):
                        return False
                if state == "WARNING":
                    return self._delivery_due(device, "link_flaps", state, "WARNING")
        return True

    def _flap_incident_retired(self, device, current):
        """Only report recovery for previously flapping ports still measured."""
        if not self._slack_enabled() or not self._state_severity_rank(
                self.get_alert_state(device, "link_flaps")):
            return False
        affected = self._flap_incident_ports(device)
        return affected is None or bool(affected - current.keys())

    def _load_flap_history(self):
        """Parse flap_history.json once per run and index its ports by device.

        Returns ``(index, error)``.  The index maps device -> list of
        ``(port, interface, entries)`` tuples; a payload-level failure is
        cached so every per-device caller keeps its loud fail-closed report
        without re-reading the whole monolith.
        """
        if self._flap_history_loaded:
            return self._flap_history_index, self._flap_history_error
        self._flap_history_loaded = True
        history_file = self.monitor_results / "flap_history.json"
        try:
            payload = json.loads(history_file.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("link-flap history root must be an object")
            histories = payload.get("flapping_hist")
            if not isinstance(histories, dict):
                raise ValueError("flapping_hist is missing")

            last_update = payload.get("last_update")
            if isinstance(last_update, bool) or not isinstance(
                    last_update, (int, float)):
                raise ValueError("last_update is missing or invalid")
            if not math.isfinite(float(last_update)):
                raise ValueError("last_update is not finite")
            history_age = time.time() - float(last_update)
            if history_age < -300:
                raise ValueError("link-flap history timestamp is in the future")
            max_age_seconds = self.get_data_max_age_seconds()
            if history_age > max_age_seconds:
                raise ValueError(
                    f"link-flap history is stale ({history_age / 60:.1f} minutes old)"
                )

            index = {}
            for port, entries in histories.items():
                if not isinstance(port, str) or ":" not in port:
                    continue
                port_device, interface = port.split(":", 1)
                index.setdefault(port_device, []).append(
                    (port, interface, entries)
                )
            self._flap_history_index = index
            self._flap_history_saved_at = float(last_update)
            last_readings = payload.get("prev_sample_time")
            self._flap_last_readings = (
                last_readings if isinstance(last_readings, dict) else {}
            )
            # Validate and index once as well: partial fabrics can have
            # thousands of unavailable devices, consulted by every caller.
            self._flap_unavailable_devices = None
            try:
                coverage = payload.get("collection_coverage")
                unavailable = coverage["unavailable_devices"]
                expected = int(coverage["expected_devices"])
                current = int(coverage["current_devices"])
                if (isinstance(unavailable, list) and expected > 0
                        and 0 < current <= expected):
                    unavailable = set(unavailable)
                    if len(unavailable) == expected - current:
                        # Do not clear a port incident when its last event
                        # ages out while a short inventory awaits confirmation.
                        unavailable.update(
                            port.partition(":")[0]
                            for port in payload.get("absent_since", {})
                        )
                        # A repeated snapshot can lose in-window events
                        # solely through the passage of time.
                        unavailable.update(coverage.get("replayed_devices", ()))
                        self._flap_unavailable_devices = unavailable
            except (TypeError, ValueError, KeyError, OverflowError):
                pass
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self._flap_history_error = exc
        return self._flap_history_index, self._flap_history_error

    def _flap_device_coverage_current(self, device):
        """Only complete current device coverage may clear its flap alarm.

        Positive events remain usable on a partially collected device. Old
        formats without coverage are readable but cannot prove an all-clear.
        """
        unavailable = getattr(self, "_flap_unavailable_devices", None)
        if unavailable is not None and device not in unavailable:
            return True
        print(f"    ⚠️ Preserving link-flap state for {device}: incomplete collection coverage")
        self.had_error = True
        return False

    def get_device_flap_counts(self, device, window_seconds=3600,
                               newest_at_rate=True, by_share=False, *, precise_rate=False):
        """Return per-interface flap deltas recorded inside the time window.

        An interval shorter than the window that began before it counts by
        the part of it within the window, as the Flap page grades, and from
        the instant its history was saved with while that is within the
        window.
        ``newest_at_rate=False`` leaves out the newest interval that does
        not fit the window: the count of a column of the Flap page.
        ``precise_rate=True`` preserves the newest interval's hourly rate
        for threshold checks. Its default one-decimal display value may
        round up across a threshold the Flap page did not reach.
        ``by_share=True`` counts an interval that began before the window by
        the part of it within the window, from the instant the history was
        saved with: the count of the 12h and 24h columns of that page."""
        asset_stats = self.get_asset_stats([device])
        if not asset_stats:
            return None
        asset_status = asset_stats["statuses"].get(device, "unknown")
        if asset_status == "unreachable":
            print(f"    ⚠️ Skipping link flaps for unreachable device {device}")
            return None
        if asset_status != "successful":
            print(
                f"    ❌ Link-flap data is not current for {device}: "
                f"asset status is {asset_status}"
            )
            self.had_error = True
            return None

        history_file = self.monitor_results / "flap_history.json"
        if not history_file.exists():
            print(f"    ❌ Link-flap history is missing for {device}")
            self.had_error = True
            return None

        index, load_error = self._load_flap_history()
        if load_error is not None or index is None:
            print(f"    ❌ Could not evaluate link flaps for {device}: {load_error}")
            self.had_error = True
            return None

        try:
            now = time.time()
            window = max(float(window_seconds), 0)
            cutoff = now - window
            counts = {}
            last_readings = getattr(self, "_flap_last_readings", None) or {}
            saved_at = getattr(self, "_flap_history_saved_at", None)
            window_end = saved_at if by_share and saved_at is not None else now
            # The window the Flap page grades by ends where its history was
            # saved: the alerts run minutes after it, and from their own time
            # an interval of the page's last hour began before theirs.
            graded_end = (
                saved_at
                if saved_at is not None and 0.0 <= now - saved_at <= window
                else now
            )
            for port, interface, entries in index.get(device, []):
                total = 0
                share = 0.0
                part = 0.0
                # Mirror of link_flap_analyzer's grading: a poll interval
                # that does not fit the window is in no count of it, so
                # alerting would stay OK forever at a slow cadence. The
                # interval that ended at the port's last reading counts at
                # its own rate (its flaps as they are when it is shorter
                # than the window), and for no longer than it lasted.
                at_rate = 0.0
                try:
                    last_reading = float(last_readings.get(port))
                except (TypeError, ValueError):
                    last_reading = None
                if not isinstance(entries, list):
                    raise ValueError(f"invalid flap history for {port}")
                for entry in entries:
                    if not isinstance(entry, (list, tuple)) or len(entry) < 3:
                        raise ValueError(f"invalid flap sample for {port}")
                    timestamp = float(entry[0])
                    flap_count = int(entry[2])
                    if not math.isfinite(timestamp) or timestamp > now + 300:
                        raise ValueError(f"invalid flap timestamp for {port}")
                    if len(entry) >= 5:
                        interval_seconds = max(float(entry[4]), 0.0)
                        if not math.isfinite(interval_seconds):
                            raise ValueError(f"invalid flap interval for {port}")
                        sample_age = max(now - timestamp, 0.0)
                        graded_age = max(graded_end - timestamp, 0.0)
                        fits_window = graded_age + interval_seconds <= window
                        if by_share:
                            # Mirror of link_flap_analyzer.flaps_within.
                            past = max(0.0, window_end - timestamp)
                            if past + interval_seconds <= window:
                                share += float(flap_count)
                            elif past < window:
                                share += (
                                    flap_count * (window - past) / interval_seconds
                                )
                            continue
                        if (newest_at_rate and not fits_window and flap_count > 0
                                and last_reading is not None
                                and abs(timestamp - last_reading) <= 1.0
                                and sample_age <= interval_seconds):
                            at_rate += (
                                flap_count * window / max(interval_seconds, window)
                            )
                        elif (not fits_window and interval_seconds < window
                                and graded_age < window):
                            # Mirror of link_flap_analyzer.flaps_of_the_hour:
                            # an interval shorter than the window that began
                            # before it, by the part of it within the window.
                            part += (
                                flap_count * (window - graded_age) / interval_seconds
                            )
                    else:
                        # Legacy samples do not say which poll interval produced
                        # the delta. Never assign those deltas to a short window.
                        fits_window = window >= 3600 and timestamp >= cutoff
                        if by_share:
                            if max(0.0, window_end - timestamp) <= window:
                                share += flap_count
                            continue
                    if fits_window and flap_count > 0:
                        total += flap_count
                if by_share:
                    total = int(share + 0.5)
                else:
                    total += int(part + 0.5)
                if at_rate:
                    scaled = total + at_rate
                    total = int(scaled) if scaled.is_integer() else scaled
                    if not precise_rate:
                        total = round(total, 1)
                counts[interface] = total
            return counts
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(f"    ❌ Could not evaluate link flaps for {device}: {exc}")
            self.had_error = True
            return None

    def get_device_flap_day_warnings(self, device):
        """Per-interface flaps of the last 24 hours that reach the daily
        warning of the Flap page (link_flap_analyzer.FLAPS_PER_DAY_WARNING).

        ``None`` when the history cannot be read, as the hourly counts are."""
        counts = self.get_device_flap_counts(
            device, window_seconds=86400, newest_at_rate=False, by_share=True
        )
        if counts is None:
            return None
        return {
            interface: count for interface, count in counts.items()
            if count >= LINK_FLAPS_PER_DAY_WARNING
        }

    def _critical_flaps(self, device):
        """[(port, flaps)] of a device that flapped too often in the last hour, as on the Flap page."""
        try:
            limit = bgp_thresholds.link_flap_limits(self.config.get('thresholds', {}).get('network', {}))[1]
        except (OverflowError, TypeError, ValueError):
            limit = 20
        counts = self.get_device_flap_counts(device, window_seconds=3600, precise_rate=True) or {}
        return sorted((port, count) for port, count in counts.items() if 0 < limit <= count)

    def _log_lines(self, device, *grades, began=None):
        """{kind: line} of the log lines of these grades of a device, those of the report, the oldest first.

        *began* gets {(device, kind): when the first and the last of them were written, by the clock of this server}.
        """
        lines, report = {}, self._load_log_summary() or {}
        texts = (report.get("recent_messages") or {}).get(device) or ()
        written = (report.get("recent_at") or {}).get(device) or ()
        for grade in grades:
            for number, text in enumerate(texts):
                if str(text).startswith(f"[{grade}] "):
                    # Without its time and the name of the switch, and without the clock of the kernel, whose own log has no name
                    line = re.sub(r"^(?:[A-Z][a-z]{2} +\d+ [\d:.]+|\d{4}-\S+) (?:\S+ )?", "", str(text)[len(grade) + 3:])
                    line = re.sub(r"^(?:kernel: )?\[ *\d+\.\d+\] ", "kernel: ", line)
                    if grade != "CRITICAL" and LOST_BY_A_BOND.search(line):
                        continue        # of a server that restarts: counted, and never named
                    kind = kind_of_line(line)
                    lines[kind] = line
                    if began is not None:
                        at = written[number] if number < len(written) else 0
                        began[device, kind] = began.get((device, kind), (at, at))[0], at
        # FRR writes %NOTIFICATION, Cease or Hold Timer Expired, just before the line that says that the session is down
        down = {peer for line in lines.values() for peer in re.findall(r"%ADJCHANGE: neighbor ([^\s(]+)\S* .*\bDown\b", line)}
        return {kind: line for kind, line in lines.items()
                if not {*re.findall(r"%NOTIFICATION: .*\bneighbor ([^\s(]+)\S* [46]/", line)} & down}

    @staticmethod
    def _clock(at):
        """The time of a line of the log before it, by the clock of this server; nothing where no report has it."""
        return time.strftime("%H:%M ", time.localtime(at)) if at else ""

    def _configured_peers(self, device):
        """The BGP neighbors that *device* has in its configuration, or None when no report says it. A neighbor of a "listen
        range" is in the list of a switch for as long as its host is there."""
        self._load_bgp_current_stats()
        stats = (self._bgp_current_stats or {}).get(device)
        if isinstance(stats, dict) and stats.get("data_status") != "current":
            stats = stats.get("last_known_stats")       # not read in this scan: its configuration is the same
        if (not isinstance(stats, dict) or not isinstance(stats.get("neighbors"), list)
                or stats.get("neighbor_inventory_complete") is False):      # a provider can be missing in it
            return None
        names = [peer.get("neighbor_name") for peer in stats["neighbors"] if isinstance(peer, dict) and not peer.get("dynamic")]
        return {part.rstrip(")") for name in [*names, *(stats.get("configured_before") or ())]     # or had in the last hours
                for part in str(name).split("(")}

    @staticmethod
    def _everyday(line, switches, configured=lambda: None):
        """What a server that reboots makes a switch write: "links" of its ports, "sessions with hosts" that are none of
        *switches*, or None. A provider, a firewall or a host that peers with an address is told by its name, unless the
        address is not among the *configured* neighbors."""
        if re.match(r"kernel: (?!(?:\[[^\]]*\] )?peer[-_]?link\b).*(?:\bswp\d.*\blink\b.*\bdown\b|\brunning without any active interface\b)", line, re.I):
            return "links"
        peer = re.search(r"%ADJCHANGE: neighbor ([^\s(]+)(?:\(([^)]*)\))? .*\bDown\b", line)
        host = (peer[2] or "").partition(".")[0].lower() if peer else ""
        if not peer or host in switches:
            return None
        if re.fullmatch(r"(?!peer[-_]?link)[a-z][\w.-]*", peer[1], re.I):
            # No "listen range" makes a neighbor on an interface: here the words tell that somebody took it out
            return "sessions with hosts" if host and "Neighbor deleted" not in line else None
        known = configured()        # nobody configured it: "bgp listen range"
        return "sessions with hosts" if known is not None and peer[1] not in known else None

    def check_log_alerts(self, device):
        """Check for critical system logs"""
        if not self.config.get('alert_types', {}).get('log_alerts', True):
            return

        counts = self.get_device_log_counts(device)
        if counts is None:
            print(
                f"    ⚠️ Skipping log state for {device}: "
                "processed log summary is unavailable"
            )
            return

        if counts["critical"] > 0:
            current_state = "CRITICAL"
        elif counts["errors"] + counts["warnings"] > counts["everyday"]:     # more than the links of a server that restarts
            current_state = "WARNING"
        else:
            current_state = "OK"

        # Each kind of critical line is a fault of its own, that there are
        # warnings is one. Of those each kind is known as well: one that comes
        # and goes must not stand for another that is written after it.
        began = {}
        lines = self._log_lines(device, *(("CRITICAL",) if counts["critical"] > 0 else ("WARNING", "ERROR")), began=began)
        lines = {kind: self._clock(began[device, kind][1]) + line for kind, line in lines.items()}
        warnings = [f"warning {kind}" for kind in lines] if current_state == "WARNING" else []
        items = dict.fromkeys(lines or [""], 2) if counts["critical"] > 0 else dict.fromkeys(["warning", *warnings], 1) if current_state == "WARNING" else {}
        last = self.get_alert_state(device, "system_logs")
        rank = int(self._state_severity_rank(last))
        told = dict.fromkeys(items, rank) if rank and not self._alert_marker_file(device, "system_logs", "known").is_file() else None
        # The same critical line again, after the one before has left the report: it is known to come and go, but it happened.
        # Not so where there are more than the twenty that the report hands on: one was away because of the others
        written = {kind: began[device, kind][1] for kind in lines} if 0 < counts["critical"] <= 20 else {}
        news, told_now = self._news(device, "system_logs", items, told, alone=warnings, written=written)

        send_recovery = self.config.get('frequency', {}).get(
            'send_recovery', True
        )
        if current_state == "OK" and not send_recovery:
            self.record_state_without_delivery(
                device, "system_logs", current_state
            )
        elif items and not news and self._nothing_new(device, "system_logs", current_state, last):
            pass
        elif self.should_send_alert(device, "system_logs", current_state, news=bool(news)):
            if current_state == "CRITICAL":
                # Of what is new the oldest first: the cause, and then what followed from it
                shown = [line for told in (False, True) for line in rarest_first([lines[key] for key in ([*lines][::-1] if told else lines) if (key not in news) == told])]
                self.send_stateful_notification(
                    "Critical System Logs",
                    f"Found {counts['critical']} critical log entries" + (f": {self._names_text(shown)}" if shown else ""),
                    "CRITICAL", device, "system_logs", current_state, after=told_now,
                )
            elif current_state == "WARNING":
                self.send_stateful_notification(
                    "System Log Warning",
                    (f"Found {counts['errors']} error and {counts['warnings']} warning log entries"
                     + (f": {self._names_text([*lines.values()][::-1])}" if lines else "")),
                    "WARNING", device, "system_logs", current_state, after=told_now,
                )
            else:
                self.send_stateful_notification(
                    "System Logs Clear",
                    "No critical, error, or warning log entries detected" + (
                        f", but {counts['everyday']} of bonds that lost a link, as with a server that restarts" if counts["everyday"] else ""),
                    "RECOVERED", device, "system_logs", current_state,
                )

    def get_inventory_devices(self):
        """Return every configured hostname from devices.yaml in inventory order."""
        if self._inventory_devices is not None:
            return list(self._inventory_devices)
        devices_file = self.script_dir / "devices.yaml"
        try:
            with open(devices_file, 'r') as f:
                config = yaml.safe_load(f) or {}
        except (OSError, yaml.YAMLError) as e:
            print(f"❌ Error reading device inventory: {e}")
            self._inventory_devices = []
            return []

        configured = config.get('devices', {})
        if not isinstance(configured, dict):
            print("❌ Invalid devices.yaml: 'devices' must be a mapping")
            self._inventory_devices = []
            return []

        hostnames = []
        for ip, device_config in configured.items():
            if isinstance(device_config, str):
                hostname = re.sub(
                    r'\s+@[A-Za-z0-9_.-]+\s*$', '', device_config
                ).strip()
            elif isinstance(device_config, dict):
                hostname = str(device_config.get('hostname', '')).strip()
            else:
                hostname = ''

            if not hostname:
                print(f"⚠️ Device {ip} has no hostname; excluding it from alert labels")
                continue
            if hostname not in hostnames:
                hostnames.append(hostname)

        self._inventory_devices = hostnames
        return list(hostnames)

    def _load_asset_rows(self):
        """Read and validate the assets snapshot once per run; cache the rows."""
        if self._asset_rows_loaded:
            return self._asset_rows
        self._asset_rows_loaded = True
        if (isinstance(self.run_manifest, dict) and
                self.run_manifest.get("pipeline_complete")):
            assets_file = (
                self.monitor_results / ".pipeline-inputs" / "assets.ini"
            )
        else:
            assets_file = self.script_dir / "assets.ini"
        if not assets_file.exists():
            print("❌ assets.ini is missing")
            self.had_error = True
            return None
        if not self.source_matches_run_manifest("assets", assets_file):
            return None

        max_age_seconds = self.get_data_max_age_seconds()

        try:
            file_mtime = assets_file.stat().st_mtime
            lines = assets_file.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
            nonempty = [line.strip() for line in lines if line.strip()]
            expected_header = (
                "DEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME "
                "STATUS LAST-SEEN"
            )
            # assets.sh writes a column-padded header; compare tokens, not text.
            if (len(nonempty) < 3 or
                    tuple(nonempty[1].split()) != tuple(expected_header.split())):
                raise ValueError("missing or invalid assets header")
            # Shared fold-aware parser: the naive Created time is ambiguous
            # during the DST fall-back hour; also honors the shared
            # ASSET_TIMESTAMP_TOLERANCE_SECONDS knob instead of a local 120.
            snapshot_time = parse_created_timestamp(
                nonempty[0].removeprefix("Created on "),
                file_mtime,
                asset_timestamp_tolerance_seconds(),
            )
            if snapshot_time is None:
                raise ValueError(
                    "assets Created time is invalid or does not match file mtime"
                )
            age = time.time() - snapshot_time
            if age < -300 or age > max_age_seconds:
                raise ValueError("assets snapshot is stale or from the future")

            rows = {}
            allowed = {"OK", "UNREACHABLE", "SSH-FAILED", "NO-INFO"}
            for line in nonempty[2:]:
                parts = line.split()
                if len(parts) < 9 or parts[7].upper() not in allowed:
                    raise ValueError(f"invalid assets row: {line}")
                if parts[0] in rows:
                    raise ValueError(f"duplicate assets row: {parts[0]}")
                rows[parts[0]] = parts[7].upper()
                # Only the collector's explicit failed first attempt carries
                # both NO-INFO and Never. A missing row is not such evidence.
                if rows[parts[0]] == "NO-INFO" and parts[8] == "Never":
                    self._initial_connection_failures.add(parts[0])
        except (OSError, UnicodeError, ValueError) as e:
            print(f"❌ Error reading assets status: {e}")
            self.had_error = True
            return None

        self._asset_rows = rows
        return rows

    def get_asset_stats(self, devices):
        """Classify every inventory device using the latest assets collection.

        Existing ``successful``/``failed`` fields are retained for message
        compatibility. ``unknown`` and ``stale`` make missing/old evidence
        explicit instead of silently treating it as a success.
        """
        stats = {
            "successful": 0,
            "failed": 0,
            "unreachable": 0,
            "unknown": 0,
            "stale": 0,
            "total": len(devices),
            "statuses": {},
        }
        rows = self._load_asset_rows()
        if rows is None:
            return {}
        expected_devices = set(self.get_inventory_devices() or devices)
        if set(rows) != expected_devices:
            print(
                "❌ Error reading assets status: assets device set does not "
                "match inventory"
            )
            self.had_error = True
            return {}

        for device in devices:
            raw_status = rows.get(device)
            if raw_status is None:
                status = "unknown"
            elif raw_status == "OK":
                status = "successful"
            elif raw_status in {"UNREACHABLE", "SSH-FAILED"}:
                status = "unreachable"
            else:
                status = "unknown"

            stats["statuses"][device] = status
            if status == "successful":
                stats["successful"] += 1
            elif status == "unreachable":
                # ``failed`` is the legacy field consumed by the summary.
                stats["failed"] += 1
                stats["unreachable"] += 1
            elif status == "stale":
                stats["stale"] += 1
            else:
                stats["unknown"] += 1

        return stats

    def _still_heard(self, devices):
        """Those of *devices*, which do not answer, that a neighbor has heard over LLDP since."""
        try:
            since = (self.script_dir / "assets.ini").stat().st_mtime
        except OSError:
            return []
        heard = still_heard(self.script_dir / "lldp-results" / "lldp_neighbors.json", since)
        return [device for device in devices if device.lower() in heard]

    def _access_news(self, device, key):
        """_news of an outage, which has no names: it is there, or not."""
        told = self._state_severity_rank(self.get_alert_state(device, key)) == 2
        return self._news(device, key, {"": 2}, {"": 2} if told else None)

    def _check_access_recovery(self, device, key, title, message):
        """Re-arm on a confirmed good sample even while delivery is throttled.

        An outstanding receipt allows a later healthy poll to send the
        deferred recovery. A new outage replaces that receipt.
        """
        self._news(device, key, {})
        previous = self.get_alert_state(device, key, require_receipt=False)
        receipt = self._alert_marker_file(device, key, "delivered")
        try:
            # Pre-0.1.63 records can represent either a real delivery or a
            # muted sender. Acknowledge current reachability once, without
            # claiming delivery of the earlier incident. Preserve the old
            # record across throttling and failed sends for the next poll.
            send_recovery = self.config.get("frequency", {}).get("send_recovery", True)
            if (self._state_severity_rank(previous) and not receipt.is_file()
                    and self._read_marker_time(device, key, "timestamp") is not None
                    and send_recovery and self._slack_enabled()):
                if not self._delivery_due(device, key, "OK", previous):
                    return True
                subject = ("Fabric Availability Status" if key == "availability"
                           else "Device Reachability Status")
                return self.send_stateful_notification(
                    subject, message.replace(" again.", ".") +
                    " No delivery receipt is available for the earlier alert.",
                    "INFO", device, key, "OK")
            if previous != "OK" and not self.set_alert_state(device, key, "OK"):
                return False
            if not receipt.is_file():
                return True
            delivered = receipt.read_text().strip()
            if not self._state_severity_rank(delivered):
                return True
            if not send_recovery:
                receipt.unlink(missing_ok=True)
                return self._clear_alert_attempt(device, key)
        except OSError as exc:
            print(f"❌ Error checking {key} recovery: {exc}")
            self.had_error = True
            return False
        if self._end_waits(device, key) or not self._delivery_due(device, key, "OK", delivered):
            return True
        if key == "reachability" and delivered == "WARNING":
            title = "Device Connected"
        return self.send_stateful_notification(
            title, message, "RECOVERED", device, key, "OK")

    def check_fabric_availability(self):
        """Alert on total fabric loss using assets, independent of monitor reports."""
        devices = self.get_inventory_devices()
        if not devices:
            print("❌ No devices found for availability evaluation")
            self.had_error = True
            return False
        stats = self.get_asset_stats(devices)
        if not stats:
            return False

        available = stats["successful"]
        current_state = "OUTAGE" if available == 0 else "OK"
        if current_state == "OK":
            return self._check_access_recovery(
                "_fabric", "availability", "Fabric Availability Recovered",
                f"{available}/{len(devices)} inventory devices are reachable again.")
        news, told_now = self._access_news("_fabric", "availability")
        if not news:
            return self.set_alert_state("_fabric", "availability", current_state)
        if not self.should_send_alert(
                "_fabric", "availability", current_state, news=True):
            return True

        unavailable = [
            device for device, status in stats["statuses"].items()
            if status != "successful"
        ]
        message = (
            f"No inventory device is reachable ({len(unavailable)}/"
            f"{len(devices)} unavailable). Devices: "
            + ", ".join(unavailable[:25])
        )
        if len(unavailable) > 25:
            message += f" … and {len(unavailable) - 25} more"
        return self.send_stateful_notification(
            "Fabric Availability Outage", message, "CRITICAL",
            "_fabric", "availability", current_state, after=told_now,
        )

    _DEVICE_ALERTS = (
        "asic_temp", "ber_health", "bgp_neighbors", "bgp_session_flaps",
        "bgp_update_storm", "cpu_fault_cores", "cpu_load_per_core", "cpu_temp",
        "device_reboot", "fan_speed", "link_flaps", "memory_usage",
        "optical_health", "own_verdict", "power_supply", "reachability", "sensor_alarm",
        "service_restart", "services", "system_logs", "upkeep",
    )

    def _forget_removed_devices(self, devices):
        """Drop the alert states of devices that left the inventory.

        A device that is added back later has nothing reported about it, so a
        fault it still has is announced again.
        """
        known = {*devices, "_fabric"}
        try:
            for path in self.state_dir.iterdir():
                stem = path.name.rpartition(".")[0]
                device = next((stem[:-len(kind) - 1] for kind in self._DEVICE_ALERTS
                               if stem.endswith("_" + kind)), "")
                if device and device not in known:
                    path.unlink(missing_ok=True)
        except OSError as exc:
            print(f"❌ Error removing alert states of removed devices: {exc}")
            self.had_error = True

    def check_all_devices(self):
        """Check alerts for all monitored devices"""
        if not self.config:
            if self.notifications_disabled:
                return True
            print("❌ Notifications configuration could not be loaded")
            return False

        if self.monitor_is_stale():
            return False
        self.run_manifest = self.load_run_manifest()
        if self.run_manifest is False:
            return False
            
        # Get alert strategy
        alert_strategy = self.config.get('alert_strategy', {})
        mode = re.sub(r'[-\s]+', '_', str(alert_strategy.get('mode') or 'summary').strip().lower())
        
        print(f"Checking alerts for all devices (mode: {mode})...")
        
        # devices.yaml is the source of truth. Fall back to collected files only
        # for older/misconfigured installations where inventory cannot be read.
        devices = self.get_inventory_devices()
        if not devices:
            hardware_dir = self.monitor_results / "hardware-data"
            device_files = glob.glob(str(hardware_dir / "*_hardware.txt"))
            devices = [os.path.basename(f).replace('_hardware.txt', '') for f in device_files]
            if devices:
                print("⚠️ Using collected hardware files because devices.yaml is empty")
        
        if not devices:
            print("❌ No devices found in inventory or collected hardware data")
            self.had_error = True
            return False

        manifest_device_count = self.run_manifest.get("device_count")
        if manifest_device_count != len(devices):
            print(
                "❌ Current-run manifest device count does not match inventory "
                f"({manifest_device_count} != {len(devices)})"
            )
            self.had_error = True
            return False
            
        print(f"Found {len(devices)} devices to check")
        if self.get_inventory_devices():
            self._forget_removed_devices(devices)
        
        if mode == "summary":
            if not self.send_summary_alert(devices):
                self.had_error = True
            self.check_always_immediate_alerts(devices)
        elif mode == "change_only":
            self.check_changes_only(devices)
            self.check_always_immediate_alerts(devices)
        elif mode == "immediate":
            self.check_immediate_alerts(devices)
        else:
            print(f"❌ Unsupported alert strategy mode: {mode!r}")
            self.had_error = True
        
        print("Alert check completed")
        return not self.had_error

    _extract_hardware_temperatures = staticmethod(parse_temperatures)

    def _read_bgp_incident(self, device, key):
        try:
            peers = json.loads(self._alert_marker_file(device, key, "peers").read_text())
            if isinstance(peers, list) and all(isinstance(p, str) for p in peers):
                # 0.1.63 wrote the session names at the reported grade.
                return dict.fromkeys(peers, self.get_alert_state(device, key))
            if isinstance(peers, dict) and all(
                    grade in ("WARNING", "CRITICAL") for grade in peers.values()):
                return peers
            raise ValueError("invalid incident peer list")
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            self.had_error = True
            print(f"❌ Error loading {key} sessions: {exc}")
            return {}

    def _track_bgp_incident(self, device, key, metric, affected):
        """Require fresh evidence for the sessions in the delivered incident.

        For pre-upgrade incidents, reconstruct the original session set from
        the delivery window. Without matching evidence require full coverage.
        """
        stats = (self._bgp_current_stats or {}).get(device, {})
        if stats.get("replayed") and not any(affected.values()):
            # Expiration of an old event alone cannot confirm recovery.
            return False, set()
        complete = stats.get(metric + "_compared") is not False
        compared = stats.get("compared_sessions", {}).get(metric)
        if not isinstance(compared, list):
            return complete, set()
        state = self.get_alert_state(device, key)
        active = self._state_severity_rank(state)
        previous = self._read_bgp_incident(device, key) if active else {}
        if active and not previous:
            delivered = self._read_marker_time(device, key, "timestamp")
            if delivered is not None and 0 < delivered <= time.time():
                flaps = metric == "flaps"
                reader = (self.get_device_bgp_flap_counts if flaps
                          else self.get_device_bgp_update_storms)
                values = reader(device, as_of=delivered) or {}
                limits = bgp_thresholds.resolve(
                    self.config.get("thresholds", {}).get("network", {}))
                threshold = "bgp_flaps" if flaps else "bgp_update_storm"
                previous = {peer: state for peer, value in values.items()
                            if bgp_thresholds.grade(limits, threshold, value)
                            == state.lower()}
                if previous:
                    self._atomic_write_state(self._alert_marker_file(device, key, "peers"),
                                             json.dumps(previous, sort_keys=True))
        unresolved = previous.keys() - set(compared)
        inventory = stats.get("compared_sessions", {}).get("inventory")
        if stats.get("inventory_confirmed") and isinstance(inventory, list):
            # Honor recent, still active events. Once they expire, a
            # confirmed removal retires the incident without claiming that
            # we measured a healthy rate on a session that no longer exists.
            retired = unresolved - set(inventory) - affected["warning"] - affected["critical"]
            unresolved -= retired
            if retired and not unresolved and not any(affected.values()):
                self.record_state_without_delivery(device, key, "OK")
                return False, set()
        critical = {peer for peer in unresolved if previous[peer] == "CRITICAL"}
        # A new warning cannot lower a different session's unresolved
        # critical state. Keep per-session grades so a later recheck of
        # that critical peer releases the hold even if the warning is stale.
        # Fresh critical alerts list critical sessions only. Adding a
        # warning alongside those must not retrigger a critical bypass.
        scope = {} if affected["critical"] else dict.fromkeys(affected["warning"], "WARNING")
        scope.update({peer: previous[peer] for peer in unresolved})
        scope.update(dict.fromkeys(affected["critical"], "CRITICAL"))
        self._bgp_incidents[device, key] = scope
        # Remember independently verified peers even when another peer
        # still needs a sample. Newly affected peers wait for delivery.
        pending = {peer: previous[peer] for peer in previous.keys() & scope.keys()}
        if pending and pending != previous:
            self._atomic_write_state(self._alert_marker_file(device, key, "peers"),
                                     json.dumps(pending, sort_keys=True))
        return (not unresolved if previous else complete), critical

    @staticmethod
    def _beside(milder, unmeasured=()):
        """The warnings beside what is critical; a message about unmeasured sessions names them itself."""
        return f"; with a warning: {', '.join(milder)}" if milder and not unmeasured else ""

    def _bgp_incident_news(self, device, key, affected, unmeasured, state, critical_only=False):
        """(nothing of it is a message, whether something is news, what notes that it was told) of
        sessions that flap or flood: a number near its limit comes and goes all day (_news)."""
        items = {**({} if critical_only else dict.fromkeys(affected["warning"], 1)), **dict.fromkeys(affected["critical"] | unmeasured, 2)}
        last = self.get_alert_state(device, key)
        told = {peer: int(self._state_severity_rank(level)) for peer, level in self._read_bgp_incident(device, key).items()} if self._state_severity_rank(last) and not self._alert_marker_file(device, key, "known").is_file() else None
        news, told_now = self._news(device, key, items, told)
        return bool(items) and not news and self._nothing_new(device, key, state, last), bool(news), told_now

    def _check_bgp_session_flaps_alert(self, device, critical_only=False):
        """Evaluate BGP session flaps for one device using stateful alerts.

        ``critical_only`` is the bypass of the summary modes: it delivers a
        critical state and the recovery from one, nothing in between.
        """
        bgp_flap_counts = self.get_device_bgp_flap_counts(
            device, window_seconds=3600
        )
        if bgp_flap_counts is None:
            return
        high_flap_sessions = []
        critical_flap_sessions = []
        affected = {"warning": set(), "critical": set()}

        thresholds = self.config.get('thresholds', {}).get('network', {})
        limits = bgp_thresholds.resolve(thresholds)

        # "default/swp5" says nobody which server it is
        names = {f"{vrf}/{where}": f" ({name})" for vrf, where, name, _place in map(self._session_names, self._sessions(device)) if name != where}
        for session, flap_count in sorted(bgp_flap_counts.items()):
            grade = bgp_thresholds.grade(limits, "bgp_flaps", flap_count)
            if grade == "critical":
                critical_flap_sessions.append(f"{session}{names.get(session, '')}: {flap_count}")
            elif grade == "warning":
                high_flap_sessions.append(f"{session}{names.get(session, '')}: {flap_count}")
            else:
                continue
            affected[grade].add(session)

        can_close, unmeasured = self._track_bgp_incident(
            device, "bgp_session_flaps", "flaps", affected)
        if critical_flap_sessions:
            current_state = "CRITICAL"
        elif high_flap_sessions and unmeasured:
            if critical_only:
                return  # Warning-only changes stay in the summary.
            current_state = "CRITICAL"
            critical_flap_sessions.extend([
                f"last critical, not rechecked: {', '.join(sorted(unmeasured))}",
                f"warning: {', '.join(high_flap_sessions)}",
            ])
        elif high_flap_sessions:
            current_state = "WARNING"
        elif can_close:
            current_state = "OK"
        else:
            return

        send_recovery = self.config.get('frequency', {}).get('send_recovery', True)
        quiet, news, told_now = self._bgp_incident_news(device, "bgp_session_flaps", affected, unmeasured, current_state, critical_only)
        if critical_only and not self._critical_bypass_transition(
                device, "bgp_session_flaps", current_state):
            return
        if current_state == "OK" and not send_recovery:
            self.record_state_without_delivery(
                device, "bgp_session_flaps", current_state)
        elif not quiet and self.should_send_alert(device, "bgp_session_flaps", current_state, news=news):
            if current_state == "CRITICAL":
                self.send_stateful_notification(
                    f"⚡ Critical BGP Session Flapping",
                    f"Sessions with excessive flaps: {', '.join(critical_flap_sessions)}" + ("" if critical_only else self._beside(high_flap_sessions, unmeasured and not affected["critical"])),
                    "CRITICAL", device, "bgp_session_flaps", current_state, after=told_now
                )
            elif current_state == "WARNING":
                self.send_stateful_notification(
                    f"⚠️ BGP Session Flapping",
                    f"Sessions with flaps: {', '.join(high_flap_sessions)}",
                    "WARNING", device, "bgp_session_flaps", current_state, after=told_now
                )
            elif current_state == "OK":
                # A session that was shut, or that stayed down, stopped
                # flapping too. Do not let the title say that it is up.
                down = self._sessions_not_up(
                    device, self.get_device_bgp_flap_counts(device, 86400) or {})
                self.send_stateful_notification(
                    f"BGP Sessions Stabilized",
                    "Affected sessions are below the flap thresholds"
                    + (f". Not established now: {', '.join(down)}" if down else ""),
                    "RECOVERED", device, "bgp_session_flaps", current_state
                )

    def check_always_immediate_alerts(self, devices):
        """Deliver configured critical-bypass alerts immediately in summary/change_only modes."""
        raw_bypass = self.config.get('alert_strategy', {}).get('always_immediate')
        if not isinstance(raw_bypass, (list, tuple, set)):
            return
        enabled = {
            str(item).strip()
            for item in raw_bypass
            if isinstance(item, str) and item.strip()
        }
        if not enabled:
            return

        alert_types = self.config.get('alert_types', {})
        hw_enabled = alert_types.get('hardware_alerts', True)
        net_enabled = alert_types.get('network_alerts', True)
        sys_enabled = alert_types.get('system_alerts', True)
        send_recovery = self.config.get('frequency', {}).get('send_recovery', True)
        hw_thresholds = self.config.get('thresholds', {}).get('hardware', {})
        run_manifest = getattr(self, "run_manifest", None)

        need_hw = hw_enabled and bool(enabled & {
            "cpu_temp_critical", "asic_temp_critical", "fan_critical_failure"
        })
        watchdog_types = enabled & {"device_reboot", "service_restart"}

        self._held = []
        for device in devices:
            try:
                if need_hw:
                    hw_file = self.monitor_results / "hardware-data" / f"{device}_hardware.txt"
                    if hw_file.exists():
                        try:
                            hw_data = read_stable_pipeline_file(hw_file, run_manifest)
                        except (OSError, OverflowError, RuntimeError, TypeError, ValueError):
                            hw_data = None
                        if hw_data is not None:
                            self._check_hardware_metrics(device, hw_data, hw_thresholds, enabled)
                            if "fan_critical_failure" in enabled:
                                fans = supply_bays.loud(evaluate_fan_health(hw_data, hw_thresholds, self._empty_bays_of(device)))
                                last_fan = self.get_alert_state(device, "fan_speed") or ""
                                if (fans.get('grade') == 'CRITICAL' or last_fan.startswith(
                                        ('CRITICAL', 'WARNING'))
                                        or self._unconfirmed_incident(device, "fan_speed")):
                                    self.check_component_alert(
                                        device, fans, 'fan_speed', (('fan', 'fans'),),
                                        'Fan State / Speed', 'Fans Recovered', critical_only=True,
                                    )

                if net_enabled:
                    if "bgp_neighbors_down" in enabled:
                        bgp_status = self.get_device_bgp_status(device)
                        if bgp_status == "retired":
                            self.record_state_without_delivery(device, "bgp_neighbors", "OK")
                        elif bgp_status == "critical":
                            due, named = self._bgp_message_due(device, "CRITICAL", silent=False)
                            if due:
                                self.send_stateful_notification(
                                    "BGP Neighbors Down",
                                    self._bgp_neighbors_text(device, "CRITICAL"),
                                    "CRITICAL", device, "bgp_neighbors", "CRITICAL", after=named,
                                )
                        elif bgp_status in ("established", "warning"):
                            # What stays a warning for long is no reason to
                            # keep the outage of the other neighbors open.
                            shut = 0 if bgp_status == "established" else self._sessions_up(device)
                            recovered = shut is not None
                            ended = self._critical_bypass_transition(
                                device, "bgp_neighbors", "OK" if recovered else "WARNING")
                            # A neighbor in its first minutes is not told here, and does not hold back the end either
                            self._news(device, "bgp_neighbors", {name: grade for name, grade in self._bgp_items(device, "WARNING", silent=False).items()
                                                                 if grade > 1 and not recovered})
                            if ended:
                                if not send_recovery:
                                    self.record_state_without_delivery(
                                        device, "bgp_neighbors", "OK"
                                    )
                                elif self.should_send_alert(device, "bgp_neighbors", "OK"):
                                    silent = self._silent_text(device)
                                    self.send_stateful_notification(
                                        "BGP Neighbors Recovered",
                                        "All BGP neighbors established"
                                        + (f", except {shut} administratively shut down" if shut else "")
                                        + (f". No prefixes come from {silent}" if silent else "")
                                        + self._not_up_yet_text(device),
                                        "RECOVERED", device, "bgp_neighbors", "OK",
                                    )
                    if "bgp_session_flaps" in enabled:
                        self._check_bgp_session_flaps_alert(
                            device, critical_only=True)

                if sys_enabled and watchdog_types:
                    self.check_system_watchdog_alerts(
                        device, only_types=watchdog_types
                    )
            except Exception as exc:
                print(f"    ❌ Error evaluating critical bypass for {device}: {exc}")
                self.had_error = True
        self._deliver_held()

    def _change_metrics_path(self):
        return self.state_dir / "network_summary_change_metrics.json"

    def _read_change_metrics_baseline(self):
        path = self._change_metrics_path()
        if not path.exists():
            return None
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else None
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _write_change_metrics_baseline(self, metrics):
        return self._atomic_write_state(
            self._change_metrics_path(),
            json.dumps(metrics, sort_keys=True, separators=(',', ':')),
        )

    def _collect_change_metrics(self, devices, asset_stats):
        """Capture per-device temp/fan readings and online count for change_threshold."""
        hw_thresholds = self.config.get('thresholds', {}).get('hardware', {})
        run_manifest = getattr(self, "run_manifest", None)
        per_device = {}
        for device in devices:
            hw_file = self.monitor_results / "hardware-data" / f"{device}_hardware.txt"
            if not hw_file.exists():
                continue
            try:
                hw_data = read_stable_pipeline_file(hw_file, run_manifest)
            except (OSError, OverflowError, RuntimeError, TypeError, ValueError):
                continue
            cpu_temp, asic_temp = self._extract_hardware_temperatures(hw_data)
            fans = evaluate_fan_health(hw_data, hw_thresholds)
            rpms = [
                float(row['rpm'])
                for row in fans.get('fans', [])
                if isinstance(row.get('rpm'), (int, float)) and math.isfinite(row['rpm'])
            ]
            entry = {}
            if cpu_temp is not None:
                entry['cpu_temp'] = round(cpu_temp, 2)
            if asic_temp is not None:
                entry['asic_temp'] = round(asic_temp, 2)
            if rpms:
                entry['min_fan_rpm'] = round(min(rpms), 1)
            if entry:
                per_device[device] = entry
        return {
            'online_devices': int(asset_stats.get('successful', 0)),
            'devices': per_device,
        }

    def _detect_metric_threshold_changes(self, current_metrics):
        """Return human-readable metric changes exceeding alert_strategy.change_threshold."""
        baseline = self._read_change_metrics_baseline()
        if not baseline:
            return []
        cfg = self.config.get('alert_strategy', {}).get('change_threshold') or {}
        try:
            temp_threshold = float(cfg.get('temperature_change', 10))
        except (TypeError, ValueError):
            temp_threshold = 10.0
        try:
            fan_threshold = float(cfg.get('fan_change', 1000))
        except (TypeError, ValueError):
            fan_threshold = 1000.0
        try:
            device_threshold = int(cfg.get('device_count_change', 1))
        except (TypeError, ValueError):
            device_threshold = 1

        changes = []
        if device_threshold > 0:
            prev_online = baseline.get('online_devices')
            curr_online = current_metrics.get('online_devices')
            if isinstance(prev_online, int) and isinstance(curr_online, int):
                if abs(curr_online - prev_online) >= device_threshold:
                    changes.append(
                        f"Online devices changed: {prev_online} -> {curr_online}"
                    )

        prev_devices = baseline.get('devices') or {}
        curr_devices = current_metrics.get('devices') or {}
        for device in sorted(curr_devices):
            prev = prev_devices.get(device)
            if not isinstance(prev, dict):
                continue
            curr = curr_devices[device]
            if temp_threshold > 0:
                if 'cpu_temp' in curr and 'cpu_temp' in prev:
                    if abs(curr['cpu_temp'] - prev['cpu_temp']) >= temp_threshold:
                        changes.append(
                            f"{device} CPU temp: {prev['cpu_temp']:.1f}°C -> {curr['cpu_temp']:.1f}°C"
                        )
                if 'asic_temp' in curr and 'asic_temp' in prev:
                    if abs(curr['asic_temp'] - prev['asic_temp']) >= temp_threshold:
                        changes.append(
                            f"{device} ASIC temp: {prev['asic_temp']:.1f}°C -> {curr['asic_temp']:.1f}°C"
                        )
            if fan_threshold > 0 and 'min_fan_rpm' in curr and 'min_fan_rpm' in prev:
                if abs(curr['min_fan_rpm'] - prev['min_fan_rpm']) >= fan_threshold:
                    changes.append(
                        f"{device} fan speed: {prev['min_fan_rpm']:.0f} -> {curr['min_fan_rpm']:.0f} RPM"
                    )
        return changes

    def check_device_reachability_alerts(self, devices):
        """One alert per device that stopped answering the asset collection.

        The fabric availability alert fires only when no device answers, so
        a single switch going dark sent nothing in immediate mode.
        """
        if not self.config.get('alert_types', {}).get('system_alerts', True):
            return
        stats = self.get_asset_stats(devices)
        if not stats or stats.get("successful", 0) == 0:
            # No evidence, or a total outage that the fabric alert reports.
            return
        for device in devices:
            status = stats["statuses"].get(device)
            if status == "unreachable":
                news, told_now = self._access_news(device, "reachability")
                if not news:
                    self.set_alert_state(device, "reachability", "CRITICAL")
                elif self.should_send_alert(device, "reachability", "CRITICAL", news=True):
                    self.send_stateful_notification(
                        "Device Unreachable",
                        "The device did not answer the last asset collection "
                        "(ping or SSH failed)." + (
                            " Its neighbors still see it over LLDP: check its management port and its login."
                            if self._still_heard([device]) else ""),
                        "CRITICAL", device, "reachability", "CRITICAL", after=told_now,
                    )
            elif status == "unknown" and device in self._initial_connection_failures:
                if self.should_send_alert(device, "reachability", "WARNING"):
                    self.send_stateful_notification(
                        "Initial Device Connection Failed",
                        "The first asset collection failed. No successful connection is on record.",
                        "WARNING", device, "reachability", "WARNING",
                    )
            elif status == "successful":
                self._check_access_recovery(
                    device, "reachability", "Device Reachable Again",
                    "The device answers the asset collection.")
            # unknown / stale evidence changes nothing.

    def check_immediate_alerts(self, devices):
        """Run every enabled alert domain using individual stateful alerts."""
        self._held = []
        try:
            self.check_device_reachability_alerts(devices)
        except Exception as exc:
            print(f"    ❌ Error checking device reachability: {exc}")
            self.had_error = True
        for device in devices:
            print(f"  📍 Checking {device}...")
            try:
                self.check_hardware_alerts(device)
                self.check_system_alerts(device)
                self.check_system_watchdog_alerts(device)
                self.check_network_alerts(device)
                self.check_log_alerts(device)
            except Exception as exc:
                print(f"    ❌ Error checking {device}: {exc}")
                self.had_error = True
                continue
        self._deliver_held()
        if not self.check_lldp_alerts():
            self.had_error = True
        if not self.check_mlag_alerts():
            self.had_error = True
        if not self.check_evpn_mh_alerts():
            self.had_error = True
        if not self.check_vni_alerts():
            self.had_error = True
        if not self.check_loop_alerts():
            self.had_error = True
        for checker in (self.check_mac_alerts, self.check_shut_port_alerts, self.check_discard_alerts):
            if not checker():
                self.had_error = True
        run_manifest = getattr(self, "run_manifest", None)
        manifest_skipped = (
            set(run_manifest.get("skipped", []))
            if isinstance(run_manifest, dict) else set()
        )
        if "duplicate" in manifest_skipped:
            print("Duplicate detection skipped by configuration; no duplicate alerts.")
        elif not self.check_duplicate_alerts():
            self.had_error = True
        for domain, checker in (
            ("config-drift", self.check_config_drift_alerts),
            ("routes", self.check_routes_alerts),
            ("fabric-check", self.check_fabric_check_alerts),
        ):
            if domain in manifest_skipped:
                print(f"{domain} analysis skipped by configuration; "
                      f"no {domain} alerts.")
                continue
            if not self._domain_ran(domain):
                continue
            if not checker():
                self.had_error = True

    # In a bad night fourteen kinds are critical at once. With 15 lines no warning had a place beside them, in none of the summaries
    SUMMARY_ISSUES = 25

    def _stopped_services(self, devices):
        """{("CRITICAL", "frr is not running"): [switches]}, and the same for the clocks; how far they are off goes into clocks_off.

        These are states: one more on another switch is news, unlike one more value near its limit.
        """
        found, self.clocks_off = {}, {}
        for device in sorted(devices):
            try:
                data = read_stable_pipeline_file(
                    self.monitor_results / "hardware-data" / f"{device}_hardware.txt", getattr(self, "run_manifest", None))
            except (OSError, OverflowError, RuntimeError, TypeError, ValueError):
                continue        # not read in this scan
            for issue in parse_services(data)["issues"] + parse_upkeep(data)["issues"] + self._own_verdict(device, data)["issues"]:
                if issue["kind"] in ("service", "clock", "verdict"):
                    found.setdefault((issue["severity"], issue.get("what", issue["message"])), []).append(device)
                if issue.get("off"):
                    self.clocks_off[device] = issue["off"]
        return found

    def send_summary_alert(self, devices, *, include_schedule=True,
                           evaluate_change_thresholds=False):
        """Send dashboard-style summary alert"""
        print("Generating network health summary...")
        if (not isinstance(self.run_manifest, dict) or
                not self.run_manifest.get("pipeline_complete")):
            print(
                "❌ Summary was not sent because assets, LLDP and monitor "
                "outputs were not produced by one complete pipeline"
            )
            return False
        
        # A muted run must not consume a delivery slot, signature or metric baseline.
        if not self._slack_enabled():
            return True

        # A missing or malformed report is unknown evidence, not a healthy zero.
        total_devices = len(devices)
        hardware_stats = self.get_stats_from_html("hardware-analysis.html")
        # A switch with an empty bay for a supply is a warning of its page and none of a message
        quiet = min(int((self._load_domain_summary("hardware-summary.json") or {}).get("quiet_warnings") or 0), hardware_stats.get('warnings') or 0)
        if quiet:
            hardware_stats = hardware_stats.copy()
            hardware_stats.update(warnings=hardware_stats['warnings'] - quiet, good=(hardware_stats.get('good') or 0) + quiet)
        log_stats = self.get_log_stats_from_json()
        bgp_stats = self.get_stats_from_html("bgp-analysis.html")
        asset_stats = self.get_asset_stats(devices)
        ber_stats = self.get_stats_from_html("ber-analysis.html")
        flap_stats = self.get_stats_from_html("link-flap-analysis.html")
        lldp_stats = self.get_lldp_stats_from_ini()

        skipped = set()
        if isinstance(self.run_manifest, dict):
            skipped = set(self.run_manifest.get("skipped", []))
        optical_skipped = "optical" in skipped
        optical_stats = (
            None if optical_skipped
            else self.get_stats_from_html("optical-analysis.html")
        )
        duplicate_skipped = "duplicate" in skipped
        duplicate_stats = (
            None if duplicate_skipped else self.get_duplicate_stats()
        )
        route_stats, link_stats = (self._load_domain_summary(f"{domain}-summary.json") if self._domain_ran(domain) else {"skipped": True}
                                   for domain in ("routes", "fabric-check"))

        required_sources = {
            "assets.ini": asset_stats,
            "hardware-analysis.html": hardware_stats,
            "log_summary.json": log_stats,
            "bgp-analysis.html": bgp_stats,
            "ber-analysis.html": ber_stats,
            "link-flap-analysis.html": flap_stats,
            "lldp_results.ini": lldp_stats,
            "routes-summary.json": route_stats,
            "fabric-check-summary.json": link_stats,
        }
        if not optical_skipped:
            required_sources["optical-analysis.html"] = optical_stats
        if not duplicate_skipped:
            required_sources["duplicate-analysis.html"] = duplicate_stats
        missing_sources = [
            name for name, stats in required_sources.items() if not stats
        ]
        if missing_sources:
            print(
                "❌ Summary was not sent because required report data is "
                f"missing or invalid: {', '.join(missing_sources)}"
            )
            return False
        
        critical_issues = []
        warning_issues = []
        said = self._summary_said()

        def new_first(names, item):
            """What nobody was told of first: a line names three, and the sixth was "(+3 more)"."""
            return sorted(names, key=lambda name: item.format(name) in said)

        # Generate an aggregate open-issues summary. Warning-only reports must
        # not be sent as green/healthy.
        # The switches by name, when the page and this list are of one report
        broken = (self._load_domain_summary("hardware-summary.json") or {}).get("critical_devices") or []
        broken = broken if len(broken) == hardware_stats.get('critical', 0) else []
        if hardware_stats.get('critical', 0) > 0:
            critical_issues.append(f"🔥 Hardware: {hardware_stats['critical']} devices with critical issues" + (f" ({self._names_text(new_first(broken, 'critical hardware on {}'))})" if broken else ""))
        if hardware_stats.get('warnings', 0) > 0:
            warning_issues.append(
                f"Hardware: {hardware_stats['warnings']} devices with warnings"
            )
        if hardware_stats.get('unknown', 0) > 0:
            warning_issues.append(
                f"Hardware: {hardware_stats['unknown']} devices with unknown telemetry"
            )
        
        stopped = self._stopped_services(devices)
        for (severity, what), names in stopped.items():
            named_first = [f"{name} ({self.clocks_off[name]})" if "clock" in what and name in self.clocks_off else name for name in new_first(names, what + ' on {}')]
            (critical_issues if severity == "CRITICAL" else warning_issues).append(f"{what} on {self._names_text(named_first)}")

        # Each critical line and each port that flaps by its name, what nobody was told of first:
        # as numbers a second one was told at nine in the morning
        passing, written = {}, {}

        def named(texts, often=None, when=None):
            passing.update(dict.fromkeys(texts, 2))
            texts = [self._clock((when or {}).get(text)) + (text if len(text) <= 120 else text[:119] + "…") for told in (False, True)
                     for text in rarest_first([text for name, text in texts.items() if (name in said) == told], device=True, often=often)]
            return f" ({'; '.join(texts[:2])}{f' (+{len(texts) - 2} more)' if len(texts) > 2 else ''})" if texts else ""

        if log_stats.get('critical', 0) > 0:
            # What servers that reboot leave behind all day is one line of the whole network, after
            # the others: LLDP, BGP and MLAG name the link or session that matters. A rack that
            # goes dark has a line of its own for each of its switches. A line stays for three hours: without
            # its time "neighbor ... Down" was read as one of now, of a session that had long been up again
            lines, everyday, began, often, when = {}, {}, {}, {}, {}
            switches = {device.lower().partition(".")[0] for device in devices}
            for device in devices:
                own = {}
                for kind, line in self._log_lines(device, "CRITICAL", began=began).items():
                    what = self._everyday(line, switches, lambda: self._configured_peers(device))
                    if what:
                        own.setdefault(what, []).append((began[device, kind][1], line))
                    else:
                        lines[f"{device}: {kind}"] = (began[device, kind][0], f"{device}: {line}")
                        written[self.PASSING["critical log entries"] + f"{device}: {kind}"] = began[device, kind][1]
                        when[f"{device}: {line}"] = began[device, kind][1]
                for what, down in own.items():
                    together, down = at_once(down)
                    for rack in together:
                        # One name for a switch, also when more of them follow in the three hours of the report: servers that
                        # reboot again and again, or one after the other, were a message every forty minutes. "+": the collector
                        # and the report have room for some lines only
                        lines[f"{what} of {device}"] = (rack[0][0], f"{device}: {len(rack)}+ {what}, as {rack[-1][1]}")
                        when[lines[f"{what} of {device}"][1]] = rack[0][0]
                    everyday.setdefault(what, []).extend((at, f"{device}: {line}") for at, line in down)
            for what, down in sorted(everyday.items()):
                # Also when all are in lines of their own: what is left of them after three hours is no news
                passing[self.PASSING["critical log entries"] + what] = 2
                if not down:
                    continue
                at, newest = max(down)
                lines[what] = (min(down)[0], f"{len(down)} {what}, as {self._clock(at)}{newest}" if len(down) > 1 else newest)
                often[lines[what][1]] = len(down)
                when[lines[what][1]] = at if len(down) == 1 else 0      # of many the example has it
            # The cause is on one switch, and what followed from it on its neighbors: the oldest first
            critical_issues.append(f"Logs: {log_stats['critical']} critical log entries" + named({
                self.PASSING["critical log entries"] + name: text for name, (_at, text) in sorted(lines.items(), key=lambda row: row[1][0])}, often, when))
        # Not those of bonds that lost a link alone: every server that restarts writes them
        if log_stats.get('warnings', 0) > log_stats.get('everyday_warnings', 0):
            warning_issues.append(f"Logs: {log_stats['warnings']} warning entries")
        if log_stats.get('errors', 0) > log_stats.get('everyday_errors', 0):
            warning_issues.append(f"Logs: {log_stats['errors']} error entries")
        
        lost = []
        if bgp_stats.get('critical', 0) or bgp_stats.get('warnings', 0):
            self._load_bgp_current_stats()
            lost = sorted(((device, neighbor) for device in devices for neighbor in self._lost_neighbors(device).values()),
                          key=lambda row: (self._newest_first(row[1]), row[0]))

        def lost_names(grade):
            names = [(f"{device} lost {neighbor[0]}" + self._shut_there(device, neighbor[0]), neighbor[1])
                     for device, neighbor in lost if self._lost_grade(neighbor) == grade]
            twice = Counter(name for name, _where in names)       # a firewall with a session in two VRFs
            return self._names_text([f"{name} ({where})" if where and twice[name] > 1 else name for name, where in names])

        if bgp_stats.get('critical', 0) > 0:
            critical_issues.append(
                f"BGP: {bgp_stats['critical']} critical neighbors" + (f" ({lost_names(2)})" if lost_names(2) else "")
            )
        silent, silences, without = [], [], []
        if bgp_stats.get('warnings', 0) > 0:
            silences = sorted(((device, *row) for device in devices for row in self._silent_neighbors(device)),
                              key=lambda row: (-row[-1], row[:5]))
            silent = list(dict.fromkeys(f"{device} from {name}" for device, _vrf, _where, _family, name, *_ in silences))
            without = [(device, *row) for device in devices for row in self._without_bfd(device)]
            no_bfd = list(dict.fromkeys(f"{device} with {name}" for device, _vrf, _where, name, *_ in without))
            shut = list(dict.fromkeys(f"{device} with {self._session_names(peer)[2]}" for device in devices for peer in self._sessions(device)
                                      if peer.get("admin_down") and not str(peer.get("state")).lower().endswith("established")))
            which = "; ".join(filter(None, (lost_names(1), silent and f"no prefixes any more: {self._names_text(silent)}",
                                            no_bfd and f"BFD down: {self._names_text(no_bfd)}", shut and f"shut down: {self._names_text(shut)}")))
            warning_issues.append(
                f"BGP: {bgp_stats['warnings']} warning-state neighbors" + (f" ({which})" if which else "")
            )
        if bgp_stats.get("unresolved", 0):
            warning_issues.append(
                f"BGP: {bgp_stats['unresolved']} unresolved neighbors missing from this collection"
            )
        mlag_open, mlag_state, _closed, _told = self._open_mlag_pairs()
        self.record_state_without_delivery("_fabric", "mlag", mlag_state)
        for issues, severity, what in ((critical_issues, "critical", "broken"),
                                       (warning_issues, "warning", "with a warning")):
            pairs = [pair for pair in mlag_open if pair["severity"] == severity]
            if pairs:
                issues.append(f"MLAG: {len(pairs)} pair{'s'[:len(pairs) > 1]} {what} ({self._pairs_text(pairs)})")
        segments, segment_state, _closed, _told = self._open_segments()
        self.record_state_without_delivery("_fabric", "evpn_mh", segment_state)
        if segments:
            critical_issues.append(f"EVPN Multihoming: {len(segments)} critical segment{'s'[:len(segments) > 1]} ({self._pairs_text(segments)})")
        isolated, vni_state, _closed, _told = self._open_vnis()
        self.record_state_without_delivery("_fabric", "evpn_vni", vni_state)
        if isolated:
            critical_issues.append(f"EVPN: {len(isolated)} switch{'es'[:2 * (len(isolated) > 1)]} with isolated VNIs ({self._pairs_text(isolated)})")
        loops, loop_state, _closed, _told = self._open_loops()
        self.record_state_without_delivery("_fabric", "loop", loop_state)
        if loops:
            critical_issues.append(f"Possible loop in {self._pairs_text(loops)}")
        macs, mac_state, _closed, _told = self._open_macs()
        self.record_state_without_delivery("_fabric", "mac", mac_state)
        if macs:
            critical_issues.append(f"Duplicate MAC {self._pairs_text(macs)}")
        shut, shut_state, _closed, _told = self._open_shut_ports()
        self.record_state_without_delivery("_fabric", "port_shut", shut_state)
        if shut:
            critical_issues.append(f"Shut by the switch itself: {self._pairs_text(shut)}")
        losing, losing_state, _closed, _told = self._open_discards()
        self.record_state_without_delivery("_fabric", "discards", losing_state)
        if losing:
            critical_issues.append(f"PFC/ECN: packets discarded at {self._pairs_text(losing)}")
        storm, storm_severity = self._open_storm()
        if storm:
            (critical_issues if storm_severity == "critical" else warning_issues).append(f"BGP: {storm}")
        for name, text in (("Routes", self._open_routes_text(route_stats)), ("Fabric Check", self._open_links_text(link_stats)),
                           ("Fabric Check", self._open_links_text(link_stats, self.OWN, "critical"))):
            if text:
                critical_issues.append(f"{name}: {text}")
        for kinds in self.MAINTENANCE, self.OWN:
            if self._open_links_text(link_stats, kinds, "warning"):
                warning_issues.append(f"Fabric Check: {self._open_links_text(link_stats, kinds, 'warning')}")
        if bgp_stats.get('stale', 0) > 0:
            warning_issues.append(f"BGP: {bgp_stats['stale']} device collections stale")
        if bgp_stats.get('unknown', 0) > 0:
            warning_issues.append(f"BGP: {bgp_stats['unknown']} device collections unknown")
        
        bad = {domain: new_first(self._critical_ports(domain, stats), self.COUNTED[count] + "{}")
               for domain, stats, count in (("ber", ber_stats, "critical BER"), ("optical", optical_stats, "critical optics"))}
        if optical_stats and optical_stats.get('critical', 0) > 0:
            critical_issues.append(f"Optical: {optical_stats['critical']} ports with critical issues" + (f" ({self._names_text(bad['optical'])})" if bad["optical"] else ""))
        if optical_stats and optical_stats.get('warnings', 0) > 0:
            warning_issues.append(
                f"Optical: {optical_stats['warnings']} ports with warnings"
            )
        if optical_stats and optical_stats.get('down', 0) > 0:
            warning_issues.append(
                f"Optical: {optical_stats['down']} ports with no receive light/down state"
            )
        if optical_stats and optical_stats.get('unplugged', 0) > 0:
            # Rows are ports: one pulled module in a breakout cage empties
            # every sub-port, so the count must not be read as modules.
            warning_issues.append(
                f"Optical: {optical_stats['unplugged']} ports with an expected module unplugged"
            )
        if optical_stats and optical_stats.get('unknown', 0) > 0:
            warning_issues.append(
                f"Optical: {optical_stats['unknown']} ports with unknown diagnostics"
            )
        
        if ber_stats.get('critical', 0) > 0:
            critical_issues.append(f"BER: {ber_stats['critical']} ports with critical errors" + (f" ({self._names_text(bad['ber'])})" if bad["ber"] else ""))
        # A few symbol errors are a warning on the page and no issue here
        ber_symbols = ber_stats.get('symbols_only', 0)
        ber_warnings = ber_stats.get('warnings', 0) - ber_symbols
        if ber_warnings > 0:
            warning_issues.append(
                f"BER: {ber_warnings} ports with warnings"
            )
        # Ungraded ports are idle (no traffic and no errors: unused or down)
        # or still collecting a complete traffic sample. Neither is a fault,
        # and neither count is part of the change signature below, so
        # neither may open an issue: a WARNING raised for ports on their
        # first sample (every switch that returns from a reboot) would stay
        # the operator's last summary, because the run in which they are
        # graded sends nothing. Both counts are shown in the BER block.
        ber_idle = min(ber_stats.get('idle', 0), ber_stats.get('unknown', 0))
        ber_awaiting = ber_stats.get('unknown', 0) - ber_idle

        if flap_stats.get('critical', 0) > 0:
            critical_issues.append(f"Link Flap: {flap_stats['critical']} problematic ports" + named({
                f"{self.PASSING['critical link flaps']}{device} {port}": f"{device} {port}: {count:g} in the last hour"
                for device in devices for port, count in self._critical_flaps(device)}))
        if flap_stats.get('warnings', 0) > 0:
            warning_issues.append(
                f"Link Flap: {flap_stats['warnings']} warning ports"
            )

        unreachable_names = sorted(
            name for name, status in asset_stats.get('statuses', {}).items()
            if status == "unreachable"
        )
        if asset_stats.get('unreachable', 0) > 0:
            named = ", ".join(new_first(unreachable_names, "{} unreachable")[:5])
            if len(unreachable_names) > 5:
                named += f" and {len(unreachable_names) - 5} more"
            seen = self._still_heard(unreachable_names)
            critical_issues.append(
                f"Assets: {asset_stats['unreachable']} devices unreachable"
                + (f" ({named})" if named else "")
                + ("" if not seen else "; its neighbors still see it" if len(unreachable_names) == 1 else
                   "; their neighbors still see " + ", ".join(seen[:5]) + (f" and {len(seen) - 5} more" if len(seen) > 5 else ""))
            )
        if asset_stats.get('unknown', 0) > 0:
            warning_issues.append(
                f"Assets: {asset_stats['unknown']} devices have unknown status"
            )
        if asset_stats.get('stale', 0) > 0:
            warning_issues.append(
                f"Assets: {asset_stats['stale']} devices have stale status data"
            )
        
        lldp_empty = lldp_stats.get("total") == 0
        if lldp_empty:
            warning_issues.append("LLDP Topology: no connections were checked")
        if lldp_stats['failed'] > 0:
            critical_issues.append(f"🔗 LLDP Topology: {lldp_stats['failed']} failed connections")
        if lldp_stats['warnings'] > 0:
            warning_issues.append(
                f"LLDP Topology: {lldp_stats['warnings']} warning connections"
            )
        if lldp_stats['no_info'] > 0:
            warning_issues.append(
                f"LLDP Topology: {lldp_stats['no_info']} connections without current information"
            )

        if not duplicate_skipped:
            if duplicate_stats['active'] > 0:
                names = new_first(duplicate_stats.get("active_ips") or (), "duplicate address {}")
                critical_issues.append(
                    f"Duplicate IP: {duplicate_stats['active']} active conflicts" + (f" ({self._names_text(names)})" if names else "")
                )
            if duplicate_stats['quiesced'] > 0:
                warning_issues.append(
                    f"Duplicate IP: {duplicate_stats['quiesced']} quiesced conflicts"
                )

        report_stats = {
            "Hardware": hardware_stats,
            "Logs": log_stats,
            "BGP": bgp_stats,
            "BER": ber_stats,
            "Link Flap": flap_stats,
        }
        if optical_stats:
            report_stats["Optical"] = optical_stats
        if duplicate_stats:
            report_stats["Duplicate IP"] = duplicate_stats
        # One switch that did not answer is missing in all of them: one line
        partial = {}
        for label, report in report_stats.items():
            if report.get("coverage_partial"):
                expected = report.get("coverage_expected")
                current = report.get("coverage_current")
                suffix = (
                    f" ({current}/{expected} devices current)"
                    if expected is not None and current is not None else ""
                )
                partial.setdefault(suffix, []).append(label)
        for suffix, labels in partial.items():
            warning_issues.append(f"{', '.join(labels)}: partial collection coverage{suffix}")
        
        # Create summary signature for state tracking (include optical and LLDP).
        # Only actionable counts belong here: a port or device moving between
        # the healthy bands (excellent <-> good), or a BER port moving between
        # graded, idle and awaiting a sample, must not re-send the summary.
        # On a large fabric a few ports are always near a limit: of the
        # warnings of optics, BER and hardware only none or some counts.
        optical_signature = (
            "skipped" if optical_skipped else
            f"{int(optical_stats['warnings'] > 0)}:{optical_stats['critical']}:"
            f"{optical_stats.get('down', 0)}:"
            f"{optical_stats.get('unplugged', 0)}:"
            f"{optical_stats.get('unknown', 0)}:"
            f"{int(bool(optical_stats.get('coverage_partial')))}"
        )
        duplicate_signature = (
            "skipped" if duplicate_skipped else
            f"{duplicate_stats['active']}:{duplicate_stats['quiesced']}:"
            f"{duplicate_stats.get('coverage_expected')}:"
            f"{duplicate_stats.get('coverage_current')}:"
            f"{duplicate_stats.get('coverage_failures', 0)}:"
            f"{int(bool(duplicate_stats.get('coverage_partial')))}"
        )
        if duplicate_stats and duplicate_stats.get("active_ip_signature"):
            duplicate_signature += ":" + duplicate_stats["active_ip_signature"]
        summary_signature = "_".join(map(str, (
            total_devices,
            int(hardware_stats['warnings'] > 0), hardware_stats['critical'],
            hardware_stats.get('unknown', 0),
            int(bool(hardware_stats.get('coverage_partial'))),
            # What changes with every collection is no state change: log
            # entry totals, the sessions and ports that flapped this hour,
            # and the counts of healthy things. Those enter as "present or
            # not"; with the raw numbers the summary went out every cycle.
            int(log_stats['critical'] > 0), int(log_stats['warnings'] > log_stats.get('everyday_warnings', 0)),
            int(log_stats['errors'] > log_stats.get('everyday_errors', 0)),
            int(bool(log_stats.get('coverage_partial'))),
            bgp_stats['down'],
            int(bgp_stats.get('warnings', 0) > 0), int(bgp_stats.get('critical', 0) > 0),
            bgp_stats.get('stale', 0), bgp_stats.get('unknown', 0),
            int(bool(bgp_stats.get('coverage_partial'))),
            asset_stats['failed'],
            asset_stats['unknown'], asset_stats['stale'],
            int(ber_warnings > 0), ber_stats['critical'],
            int(bool(ber_stats.get('coverage_partial'))),
            int(flap_stats['warnings'] > 0), int(flap_stats['critical'] > 0),
            int(bool(flap_stats.get('coverage_partial'))), optical_signature,
            lldp_stats['failed'],
            lldp_stats['warnings'], lldp_stats['no_info'],
            duplicate_signature,
        )))
        # The same with a name for each, for what comes and goes (_summary_due); "number 7"
        # is one that the summary does not show, or names one by one
        words = ["", "hardware warnings", "critical hardware issues", "hardware without telemetry", "", "critical log entries", "log warnings", "log errors", "",
                 "number bgp down", "BGP warnings", "critical BGP neighbors", "", "", "", "number failed", "", "", "BER warnings", "critical BER", "", "link flaps", "critical link flaps", "",
                 *([""] if optical_skipped else ["optical warnings", "critical optics", "optics without light", "unplugged optics", "", ""]), "number lldp failed", "number lldp warnings", "number lldp unknown",
                 *(["", ""] if duplicate_skipped else ["duplicate addresses", "quiesced duplicate addresses"])]
        items = {(words[place:place + 1] or [""])[0] or (f"number {place}" if part.isdecimal() else f"number {part}"): int(part) if part.isdecimal() else 1
                 for place, part in enumerate(re.split("[_:]", summary_signature)) if part != "0"}
        items.update(passing)
        if passing:
            summary_signature += "_passing_" + hashlib.sha256(json.dumps(sorted(passing)).encode()).hexdigest()

        def without_a_name(count, left):
            """Of what has names their number is no news of its own: three of four that come and go."""
            if left > 0:
                items[count] = int(left)
            else:
                items.pop(count, None)

        if bgp_stats.get("unresolved", 0):
            items["number unresolved"] = bgp_stats["unresolved"]
            summary_signature += f"_bgp_unresolved_{bgp_stats['unresolved']}"
        if lldp_empty:
            items["number lldp empty"] = 1
            summary_signature += "_lldp_empty"
        elif lldp_stats.get("issue_signature"):
            items.update({f"LLDP {port}": grade for port, grade in (lldp_stats.get("issue_grades") or {}).items()})
            for count in ("failed", "warnings", "unknown") if lldp_stats.get("issue_grades") else ():
                without_a_name(f"number lldp {count}", 0)
            summary_signature += "_" + lldp_stats["issue_signature"]
        if mlag_open:
            summary_signature += "_mlag_" + hashlib.sha256(mlag_state.encode()).hexdigest()
        # Which VRFs, segments, links, services and sessions, not only how many
        links = self._graded_links(link_stats, sorted(check for check in self._open_links(link_stats) if check[0] in {kind for kind, *_words in (*self.LINK_FAULTS, *self.MAINTENANCE, *self.OWN)}))
        for name, opened in (("services", sorted([*key, names] for key, names in stopped.items())),
                             ("segments", segment_state if segments else ""), ("vnis", vni_state if isolated else ""), ("loops", loop_state if loops else ""), ("macs", mac_state if macs else ""),
                             ("shut", shut_state if shut else ""), ("discards", bool(losing)), ("storm", storm_severity),
                             ("routes", route_stats.get("open_losses")), ("links", links), ("silent", sorted(row[:4] for row in silences)), ("bfd", sorted(row[:3] for row in without)),
                             ("neighbors", sorted((device, *neighbor[:2], self._lost_grade(neighbor)) for device, neighbor in lost)), ("hardware", broken)):
            if opened:
                summary_signature += f"_{name}_" + hashlib.sha256(json.dumps(opened, sort_keys=True).encode()).hexdigest()
        for what, state in (("MLAG", mlag_state), ("isolated VNIs", vni_state), ("loop", loop_state), ("duplicate MAC at", mac_state), ("shut port", shut_state)):
            items.update({f"{what} {name}": grade for name, grade in self._graded(state).items()})
        items.update({name: grade for name, grade in (("discarded packets", 2 * bool(losing)), ("BGP update storm", {"critical": 2, "warning": 1}.get(storm_severity, 0))) if grade})
        items.update({"EVPN Multihoming {2} ({0})".format(*name.partition("=")): 2 for name in segment_state.partition(":")[2].split(",") if name})
        items.update({f"{kind.replace('-', ' ')} {self._link_text(ends)}": grade for (kind, ends), grade in links})
        items.update((f"{device} without prefixes from {name} ({where} {'' if vrf == 'default' else f'VRF {vrf} '}{family})", 1)
                     for device, vrf, where, family, name, *_ in silences)
        items.update((f"{device} without BFD with {name}" + (f" ({place})" if place else ""), 1) for device, _vrf, _where, name, place, _hold in without)
        # A neighbor is a warning in its first minutes: with its name that is one fault, and not two counts by turns
        items.update({f"BGP neighbor {neighbor[0]} of {device}" + (f" ({neighbor[1]})" if neighbor[1] else ""): self._lost_grade(neighbor) for device, neighbor in lost})
        rows = [row for device in devices for row in self._sessions(device)] if lost or silences or without else []
        grades = [self._lost_grade((None, None, row.get("down_since"), row.get("health"))) for row in rows if self._is_lost(row)]
        without_a_name("number bgp down", bgp_stats["down"] - len(grades))
        without_a_name("critical BGP neighbors", bgp_stats.get("critical", 0) > grades.count(2))
        without_a_name("BGP warnings", bgp_stats.get("warnings", 0) > grades.count(1) + sum(bool(row.get("no_prefixes") or row.get("bfd_down")) for row in rows))
        items.update({f"critical hardware on {device}": 2 for device in broken})
        if broken:
            without_a_name("critical hardware issues", 0)
        for domain, count in (("ber", "critical BER"), ("optical", "critical optics")):
            items.update({f"{self.COUNTED[count]}{port}": 2 for port in bad[domain]})
            if bad[domain]:
                without_a_name(count, 0)
        items.update((f"{what} on {device}", 2 if severity == "CRITICAL" else 1) for (severity, what), names in stopped.items() for device in names)
        items.update({f"{device} unreachable": 2 for device in unreachable_names})
        without_a_name("number failed", asset_stats["failed"] - len(unreachable_names))
        items.update({f"routes of {name}": grade for name, grade in self._lost_routes(route_stats).items()})
        if duplicate_stats:
            items.update({f"duplicate address {name}": 2 for name in duplicate_stats.get("active_ips") or ()})
            without_a_name("duplicate addresses", duplicate_stats["active"] - len(duplicate_stats.get("active_ips") or ()))
            if duplicate_stats.get("active_ips"):
                without_a_name("number " + duplicate_stats.get("active_ip_signature", ""), 0)
        # What the last summary named and the log does not say any more. A rack that went dark is dark after three hours as
        # well: "no open issue" was the last word about it. Of a session the BGP report knows, and of a switch that was
        # not read in this scan nobody knows what its log says
        lines_of = self.PASSING["critical log entries"]
        read = ((self._load_log_summary() or {}).get("coverage") or {}).get("current_devices") or ()
        quiet = [re.sub("[\u2460-\u2469]", lambda digit: str(ord(digit[0]) - 0x2460), name[len(lines_of):]) for name in said
                 if name.startswith(lines_of) and name not in items and "%ADJCHANGE" not in name
                 and name[len(lines_of):].partition(": ")[0].rpartition(" of ")[2] in read]      # "links" are of several
        due, told_now, away = self._summary_due(items, serious=bool(critical_issues), written=written)
        if away:
            # Without this line the summary would say that they are over, and at this
            # moment nothing else names them. What was critical stands first
            away = [f"more {name}" if name in items else name for name in sorted(away, key=lambda name: (
                not name.startswith("critical ") and (name in words or away[name] < 2), name))]
            warning_issues.append(f"Comes and goes, not there in this scan: {self._names_text(away, 8)}")
            summary_signature += "_away_" + hashlib.sha256(json.dumps(away).encode()).hexdigest()
        if unreachable_names:
            # A recovered host and a newly unreachable host can cancel
            # numerically. Track all names, including those beyond the preview.
            summary_signature += "_" + hashlib.sha256(
                json.dumps(unreachable_names).encode()).hexdigest()
        summary_rank = 2 if critical_issues else 1 if warning_issues else 0
        
        current_metrics = None
        metric_changes = []
        if evaluate_change_thresholds:
            current_metrics = self._collect_change_metrics(devices, asset_stats)
            metric_changes = self._detect_metric_threshold_changes(current_metrics)
            if not due:
                # A switch that comes and goes is told once
                metric_changes = [text for text in metric_changes if not text.startswith("Online devices changed")]

        # Check if summary changed, a change_threshold tripped, or a daily/weekly slot is due
        last_signature = self.get_alert_state("network_summary", "last_summary")
        signature_changed = summary_signature != last_signature or due == "news"
        due_daily = self.due_summary_slot() if include_schedule else None
        due_weekly = self.due_weekly_slot() if include_schedule else None
        last_weekly = self.get_alert_state("network_summary", "last_weekly_report")
        weekly_due_only = (
            bool(include_schedule and due_weekly and due_weekly != last_weekly)
            and not (signature_changed and due)
            and not metric_changes
        )

        if self.should_send_summary_alert(
                summary_signature,
                include_schedule=include_schedule,
                force_metric_change=bool(metric_changes),
                severity_rank=summary_rank, due=due):
            server_url = str(self.config.get('notifications', {}).get('server_url') or '')
            if optical_skipped:
                optical_section = "Optical Diagnostics Analysis:\n\nSkipped by configuration"
            else:
                optical_section = (
                    "Optical Diagnostics Analysis:\n\n"
                    f"Excellent: {optical_stats['excellent']}     "
                    f"Good: {optical_stats['good']}     "
                    f"Warning: {optical_stats['warnings']}     "
                    f"Down: {optical_stats.get('down', 0)}     "
                    f"Unplugged: {optical_stats.get('unplugged', 0)}     "
                    f"Unknown: {optical_stats.get('unknown', 0)}     "
                    f"Critical: {optical_stats['critical']}"
                )
            if duplicate_skipped:
                duplicate_section = (
                    "Duplicate IP Analysis Results:\n\nSkipped by configuration"
                )
            else:
                duplicate_section = (
                    "Duplicate IP Analysis Results:\n\n\n"
                    f"Active: {duplicate_stats['active']}     "
                    f"Quiesced: {duplicate_stats['quiesced']}     "
                    f"Coverage: {duplicate_stats.get('coverage_current')}"
                    f"/{duplicate_stats.get('coverage_expected')}"
                )

            lldp_section = (
                "No connections were checked in this collection."
                if lldp_empty else
                f"Successful: {lldp_stats['successful']}     Failed: {lldp_stats['failed']}     "
                f"Warnings: {lldp_stats['warnings']}     🔵 No Info: {lldp_stats['no_info'] + lldp_stats.get('no_info_once', 0)}"
                + "".join(f"     {name}: {lldp_stats[key]}" for name, key in (("Never Connected", "never_connected"), ("Without LLDP", "without_lldp"))
                          if lldp_stats.get(key))
            )
            if lldp_stats.get("issue_ports"):
                lldp_section += "\nAffected ports: " + lldp_stats["issue_ports"]
            # Create clean dashboard-style message with spacing
            title = (
                "Network Health Summary (Weekly Report)"
                if weekly_due_only
                else "Network Health Summary"
            )
            message = f"""

Total Devices: {total_devices}

─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

Hardware Health Analysis:


Excellent: {hardware_stats['excellent']}     🔵 Good: {hardware_stats['good']}     Warnings: {hardware_stats['warnings']}     Critical: {hardware_stats['critical']}


─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

Log Analysis Results:


Critical: {log_stats['critical']}     Warnings: {log_stats['warnings']}     🔵 Errors: {log_stats['errors']}


─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

Asset Analysis Results:


Successful: {asset_stats['successful']}     Failed: {asset_stats['failed']}     Unknown: {asset_stats['unknown']}     Stale: {asset_stats['stale']}


─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

LLDP Topology Analysis Results:


{lldp_section}


─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

BGP Analysis Results:


Established: {bgp_stats['established']}     Down: {bgp_stats['down']}     Warning: {bgp_stats.get('warnings', 0)}     Critical: {bgp_stats.get('critical', 0)}     Stale: {bgp_stats.get('stale', 0)}     Unknown: {bgp_stats.get('unknown', 0)}


─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

Link Flap Analysis Results:


Stable: {flap_stats['stable']}     Warnings: {flap_stats['warnings']}     Critical: {flap_stats['critical']}

─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

{optical_section}


─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

BER Analysis Results:


Excellent: {ber_stats['excellent']}     Good: {ber_stats['good']}     Warnings: {ber_stats['warnings']}{f' ({ber_symbols} for symbol errors alone)' if ber_symbols else ''}     Critical: {ber_stats['critical']}     Awaiting Sample: {ber_awaiting}     Idle: {ber_idle}


─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──

{duplicate_section}

"""
            # What the last summary did not say comes first, and what a number
            # in a block above says already comes last
            try:
                told = set(json.loads(self.get_alert_state("network_summary", "last_summary_issues")))
            except (TypeError, ValueError):
                told = set()
            open_issues = [
                f"[{level}] {issue}"
                for level, issues in (("CRITICAL", critical_issues), ("WARNING", warning_issues))
                for issue in sorted(issues, key=lambda issue: (
                    f"[{level}] {issue}" in told, bool(re.fullmatch(r"\W*[A-Z][\w ]*: \d+ [^(]*", issue))))]
            if open_issues:
                message += (
                    "\n─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──"
                    "\n\nOpen Issues:\n" + "\n".join(open_issues[:self.SUMMARY_ISSUES])
                )
                if len(open_issues) > self.SUMMARY_ISSUES:
                    message += f"\n... and {len(open_issues) - self.SUMMARY_ISSUES} more issues"
            if quiet:
                message += ("" if open_issues else "\n─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──\n\nOpen Issues:") + (
                    f"\n[INFO] Logs: no new line for three hours, which does not say that it is over: {self._names_text(quiet)}")
            if metric_changes:
                message += (
                    "\n─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──"
                    "\n\nSignificant Metric Changes:\n"
                    + "\n".join(f"- {item}" for item in metric_changes[:10])
                )
                if len(metric_changes) > 10:
                    message += f"\n... and {len(metric_changes) - 10} more changes"
                    
            # Slack link syntax; "[text](url)" is printed there as typed.
            if server_url:
                message += f"\n\n─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ──\n\n<{server_url}|View Full Dashboard>"
            
            # Send notification
            if critical_issues:
                severity = "CRITICAL"
            elif warning_issues:
                severity = "WARNING"
            else:
                severity = "INFO"
            self.record_alert_attempt("network_summary", "last_summary")
            delivered = self.send_notification(
                title, message, severity, "Network Summary"
            )

            # A failed summary remains pending and will be retried. Neither its
            # signature nor its schedule marker may claim a delivery occurred.
            if delivered:
                persisted = self.record_alert_delivery(
                    "network_summary", "last_summary", summary_signature
                )
                persisted = told_now() and persisted
                persisted = self.set_alert_state(
                    "network_summary", "last_summary_rank", str(summary_rank)
                ) and persisted
                persisted = self.set_alert_state(
                    "network_summary", "last_summary_issues", json.dumps(open_issues[:self.SUMMARY_ISSUES])
                ) and persisted
                if current_metrics is not None:
                    persisted = self._write_change_metrics_baseline(
                        current_metrics
                    ) and persisted
                if due_daily is not None:
                    persisted = self.set_alert_state(
                        "network_summary", "last_summary_time", due_daily
                    ) and persisted
                if due_weekly is not None:
                    persisted = self.set_alert_state(
                        "network_summary", "last_weekly_report", due_weekly
                    ) and persisted
                return delivered and persisted
            return False

        if current_metrics is not None:
            # New sensors can first appear long after a summary. Seed just
            # these fields without moving any existing comparison baseline,
            # including when a pending change is temporarily rate-limited.
            baseline = self._read_change_metrics_baseline()
            if not baseline or not isinstance(baseline.get("devices"), dict):
                return self._write_change_metrics_baseline(current_metrics)
            changed = False
            for device, readings in current_metrics.get("devices", {}).items():
                stored = baseline["devices"].setdefault(device, {})
                if not isinstance(stored, dict):
                    stored = baseline["devices"][device] = {}
                for key, value in readings.items():
                    if key not in stored:
                        stored[key] = value
                        changed = True
            if changed:
                return self._write_change_metrics_baseline(baseline)
        return True

    def check_lldp_alerts(self):
        """Send one fabric-wide stateful alert for the current LLDP report."""
        if not self.config.get('alert_types', {}).get('topology_alerts', True):
            return True
        stats = self.get_lldp_stats_from_ini()
        if not stats:
            return False
        if stats.get("total") == 0:
            # An explicitly completed empty report cannot close an incident.
            return True

        failed = stats["failed"]
        warnings = stats["warnings"]
        no_info = stats["no_info"]
        if failed:
            severity, notification_severity = "CRITICAL", "CRITICAL"
            title = "LLDP Topology Failures"
        elif warnings or no_info:
            severity, notification_severity = "WARNING", "WARNING"
            title = "LLDP Topology Warning"
        else:
            severity, notification_severity = "OK", "RECOVERED"
            title = "LLDP Topology Recovered"
        state = f"{severity}:{failed}:{warnings}:{no_info}"
        if stats.get("issue_signature"):
            state += ":" + stats["issue_signature"]
        previous_state = self.get_alert_state("_fabric", "lldp_topology")
        items = stats.get("issue_grades") or {}
        news, told_now = self._news("_fabric", "lldp_topology", items, items if state == previous_state else None)
        if severity == "OK" and previous_state == "UNKNOWN":
            return self.record_state_without_delivery(
                "_fabric", "lldp_topology", state
            )
        if severity == "OK" and not self.config.get('frequency', {}).get(
                'send_recovery', True):
            return self.record_state_without_delivery(
                "_fabric", "lldp_topology", state
            )
        if items and not news and self._nothing_new("_fabric", "lldp_topology", state, previous_state):
            return True
        if not self.should_send_alert("_fabric", "lldp_topology", state, news=bool(news)):
            return True
        message = (
            f"Failed connections: {failed}; warning connections: {warnings}; "
            f"connections without current information: {no_info + stats.get('no_info_once', 0)}."
            + (f" {stats['never_connected']} of the plan {'was' if stats['never_connected'] == 1 else 'were'} never connected."
               if stats.get("never_connected") else "")
            + (f" {stats['without_lldp']} lead{'s' if stats['without_lldp'] == 1 else ''} to a server without LLDP." if stats.get("without_lldp") else "")
        )
        if items:
            # What nobody was told of stands first
            reasons = stats.get("issue_reasons") or {}
            message += " Affected ports: " + self._names_text([
                port + reasons.get(port, "") for port in sorted(items, key=lambda port: (port not in news, port))])
        return self.send_stateful_notification(
            title, message, notification_severity, "_fabric",
            "lldp_topology", state, after=told_now,
        )

    @staticmethod
    def _pairs_text(pairs):
        """The MLAG pairs, EVPN Multihoming segments or loops with a finding: their switches, the bond of a segment and why."""
        text = "; ".join(pair.get("text") or f"{' / '.join(pair['switches'])}{' ' + pair['bond'] if pair.get('bond') else ''}: {pair['cause']}"
                         for pair in pairs[:3])
        return text + (f" (+{len(pairs) - 3} more)" if len(pairs) > 3 else "")

    def _open_mlag_pairs(self):
        """(pairs, state, closed, told) of the MLAG pairs with a finding.

        The state names every pair: "CRITICAL:leaf-01/leaf-02=critical". A
        pair stays open until its switches are read without a finding;
        ``closed`` says that one was. Pairs that are new come first. ``told``
        is the state of the last run under the names of today: a pair that
        was first seen from one side has the name of the other now, too.
        """
        run_manifest = getattr(self, "run_manifest", None)
        if isinstance(run_manifest, dict) and "evpn-mh" in run_manifest.get("skipped", []):
            return [], "OK", False, ""
        stats = self._load_domain_summary("evpn-mh-summary.json") or {}
        read = set(stats.get("mlag_read") or [])
        before, _, listed = self.get_alert_state("_fabric", "mlag").partition(":")
        reported = dict(item.split("=") for item in listed.split(",") if "=" in item)
        open_pairs = {}
        for pair in stats.get("mlag_open") or []:
            # One switch alone, its peer was not read: still the pair reported
            switches = set(pair["switches"])
            name = next((name for name in reported
                         if switches <= set(name.split("/")) or set(name.split("/")) <= switches),
                        "/".join(pair["switches"]))
            if set(name.split("/")) < switches:
                reported["/".join(pair["switches"])] = reported.pop(name)
                name = "/".join(pair["switches"])
            open_pairs[name] = pair
        inventory = set(self.get_inventory_devices())
        for name, severity in reported.items():
            unread = set(name.split("/")) & inventory - read
            if name not in open_pairs and unread:
                open_pairs[name] = {"switches": sorted(name.split("/")), "severity": severity,
                                    "cause": "not read completely in this scan", "unread": [name]}
        names = sorted(open_pairs, key=lambda name: (
            reported.get(name) == open_pairs[name]["severity"], open_pairs[name]["severity"], name))
        state = "OK"
        if names:
            state = min(pair["severity"] for pair in open_pairs.values()).upper() + ":" + ",".join(
                f"{name}={open_pairs[name]['severity']}" for name in sorted(names))
        closed = any(name not in open_pairs and set(name.split("/")) & read for name in reported)
        told = before + ":" + ",".join(f"{name}={reported[name]}" for name in sorted(reported)) if reported else before
        return [open_pairs[name] for name in names], state, closed, told

    def _open_segments(self):
        """(segments, state, closed, told) of the critical EVPN Multihoming segments, as for the MLAG pairs.

        The state names each with its switches: "CRITICAL:03:44:..:01=leaf-01/leaf-02".
        A segment stays open until all of its switches are read without the finding.
        """
        run_manifest = getattr(self, "run_manifest", None)
        if isinstance(run_manifest, dict) and "evpn-mh" in run_manifest.get("skipped", []):
            return [], "OK", False, ""
        stats = self._load_domain_summary("evpn-mh-summary.json") or {}
        return self._open_by_name("evpn_mh", {segment["esi"]: segment for segment in stats.get("es_open") or []},
                                  stats.get("es_read"), "{switches} {name}", stats.get("es_unread"))

    def _open_loops(self):
        """The same for the loops: 30 MACs of a VLAN that move between the same two switches are one."""
        run_manifest = getattr(self, "run_manifest", None)
        if isinstance(run_manifest, dict) and "duplicate" in run_manifest.get("skipped", []):
            return [], "OK", False, ""
        stats = self._load_domain_summary("duplicate-summary.json") or {}
        told = [item.partition("=")[0] for item in self.get_alert_state("_fabric", "loop").partition(":")[2].split(",") if "=" in item]
        found = {}
        for loop in stats.get("open_loops") or []:
            switches = loop["switches"]
            # Fewer of its switches or VLANs, or one more, in this scan: still the loop that was told
            within = lambda name: name.partition(" in ")[2].split(" + ")
            name = next((name for name in told if name not in found and set(name.partition(" in ")[0].split(" and ")) & set(switches)
                         and (set(within(name)) & set(loop["vlans"]) or len(loop["vlans"]) > 8)),
                        " and ".join(switches) + " in " + " + ".join(loop["vlans"][:8]))
            between = " and ".join(switches[:4]) + (f" (+{len(switches) - 4} more)" if len(switches) > 4 else "")
            found[name] = {"switches": switches, "text": f"{self._names_text(loop['vlans'])}: {loop['macs']} MACs " + (
                f"that moved between {between} are frozen as duplicates" if loop.get("frozen", 0) >= loop["macs"] else f"move between {between}")}
        return self._open_by_name("loop", found, stats.get("loops_read"), "{name}")

    def _open_macs(self):
        """The same for the MACs that are at a server port of two switches, with one entry for each pair of ports."""
        run_manifest = getattr(self, "run_manifest", None)
        if isinstance(run_manifest, dict) and "duplicate" in run_manifest.get("skipped", []):
            return [], "OK", False, ""
        stats = self._load_domain_summary("duplicate-summary.json") or {}
        found = {}
        for item in stats.get("open_macs") or []:
            places = [" ".join(place) for place in item["places"]]
            found[" + ".join(places)] = {"switches": sorted({switch for switch, _port in item["places"]}), "text":
                item["macs"][0] + (f" (+{item['count'] - 1} more)" if item["count"] > 1 else "") + f" in {self._names_text(item['vlans'])}: {', '.join(places)}"}
        return self._open_by_name("mac", found, stats.get("fdb_read"), "{name}")

    def _seen_twice(self, name):
        """{switch: {port: its text}} of what problem_events keeps open in the file *name* and two scans in a row have seen."""
        try:
            hosts = json.loads((self.monitor_results / name).read_text(encoding="utf-8"))["hosts"]
            looks = lambda was: (was.get("looks") or (0, 0)) if was.get("now") else (0, 0)
            # Not two looks at one moment
            return {host: {part.partition(" ")[2]: was["text"] for part, was in parts.items() if looks(was)[1] - looks(was)[0] >= 240} for host, parts in hosts.items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _open_shut_ports(self):
        """The same for the ports that their switch has shut and that the design does not have: a cable of the design is a failed one of LLDP.

        A link that goes down can take all ports of a leaf with it: from six on they are one.
        """
        folder = self.script_dir / "lldp-results"
        try:
            planned = {(row.local_device.lower(), row.local_port) for row in parse_lldp_report((folder / "lldp_results.ini").read_text(encoding="utf-8")).rows}
            read = list(json.loads((folder / "lldp_neighbors.json").read_text(encoding="utf-8"))["ports"])
        except (OSError, ValueError, KeyError, TypeError, LLDPReportError):
            return [], self.get_alert_state("_fabric", "port_shut") or "OK", False, ""
        found = {}
        for host, ports in self._seen_twice("open-port-shut.json").items():
            reasons = {}
            for port, text in ports.items():
                if (host.lower(), port) not in planned:
                    reasons.setdefault(text.partition(": ")[2] or "shut", []).append(port)
            for reason, names in reasons.items():
                names.sort(key=lambda name: [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", name)])
                for group in [names] if len(names) > 5 else [[name] for name in names]:
                    found[f"{host} {len(names) > 5 and reason or group[0]}"] = {"switches": [host], "text": f"{host} {self._names_text(group)} ({reason})"}
        return self._open_by_name("port_shut", found, read, "{name}")

    def _open_discards(self):
        """The same for the ports that discard packets of the lossless class. All together are one: none or some, as with optics at their limits."""
        run_manifest = getattr(self, "run_manifest", None)
        if isinstance(run_manifest, dict) and "pfc-ecn" in run_manifest.get("skipped", []):
            return [], "OK", False, ""
        losing = self._seen_twice("open-discards.json")
        ports = [f"{host} {port}" for host, names in sorted(losing.items()) for port in sorted(names)]
        found = {"discards": {"switches": sorted(host for host, names in losing.items() if names), "text": f"{len(ports)} port{'s'[:len(ports) > 1]} ({self._names_text(ports)})"}} if ports else {}
        return self._open_by_name("discards", found, losing, "{name}")

    def _open_storm(self):
        """(text, severity) of a BGP update storm that two scans in a row have seen, ("", "") without one."""
        run_manifest = getattr(self, "run_manifest", None)
        skipped = isinstance(run_manifest, dict) and "bgp" in run_manifest.get("skipped", [])
        storm = None if skipped else (self._load_domain_summary("bgp-summary.json") or {}).get("update_storms")
        if not storm:
            return "", ""
        switches = storm["switches"]
        return (f"update storm on {self._names_text(list(switches))}: {storm['sessions']} session{'s'[:storm['sessions'] > 1]}, "
                f"up to {storm['rate']} messages a minute more than usual" + (f"; {bgp_thresholds.source_text(storm['source'])}" if storm.get("source") else ""), storm["severity"])

    def _open_vnis(self):
        """The same for the VNIs of a switch that reach no other switch, with one entry for each switch."""
        run_manifest = getattr(self, "run_manifest", None)
        if isinstance(run_manifest, dict) and "bgp" in run_manifest.get("skipped", []):
            return [], "OK", False, ""
        stats = self._load_domain_summary("evpn-summary.json") or {}
        opened, state, closed, told = self._open_by_name("evpn_vni", {f"{row['device']} {vni}": {
            "switches": [row["device"]], "vni": f"{vni}" + (f" (VLAN {vlan})" if vlan else ""),
            "others": row["others"][0] + (f" and {row['others_total'] - 1} more carry" if row["others_total"] > 1 else " carries"),
        } for row in stats.get("isolated_vnis") or [] for vni, vlan in zip(row["vnis"], row["vlans"])}, stats.get("vnis_read"), "{name}")
        switches = {}
        for item in opened:
            switches.setdefault(item["switches"][0], []).append(item)
        return [{"switches": [name], "unread": [vni for item in items for vni in item.get("unread") or []], "text": self._vnis_text(name, items)}
                for name, items in switches.items()], state, closed, told

    def _vnis_text(self, name, items):
        seen = [item for item in items if not item.get("unread")]
        if not seen:
            return f"{name}: not read completely in this scan"
        one, same = len(seen) == 1, len({item["others"] for item in seen}) == 1
        return (f"{name}: {'VNI' if one else 'VNIs'} {self._names_text([item['vni'] for item in seen])} {'reaches' if one else 'reach'} no other switch "
                f"({seen[0]['others']} {'it' if one else 'them' if same else seen[0]['vni'].split()[0]} too)")

    def _open_by_name(self, key, found, read, words, partial=None):
        """(open, state, closed, told) of what has a name and switches; ``words`` name one that was
        not read this time, and those of ``partial`` were seen and not read completely."""
        read = set(read or [])
        unread = set(self.get_inventory_devices()) - read
        reported = dict(item.split("=") for item in self.get_alert_state("_fabric", key).partition(":")[2].split(",") if "=" in item)
        for name, names in reported.items():
            switches = set(names.split("/"))
            if name in found:
                # One switch alone, its peer was not read: still the one reported
                found[name] = {**found[name], "switches": sorted(switches.union(found[name]["switches"]))}
                reported[name] = "/".join(found[name]["switches"])
            elif name in (partial or []) or switches & unread:
                found[name] = {"switches": sorted(switches), "unread": [name], "text": words.format(
                    name=name, switches=" / ".join(sorted(switches))) + ": not read completely in this scan"}
        listed = {name: "/".join(item["switches"]) for name, item in found.items()}
        state, told = ("CRITICAL:" + ",".join(f"{name}={names[name]}" for name in sorted(names)) if names else "OK"
                       for names in (listed, reported))
        closed = any(name not in found and set(names.split("/")) & read for name, names in reported.items())
        return [found[name] for name in sorted(found, key=lambda name: (name in reported, name))], state, closed, told

    def _tell_pairs(self, key, opened, titles, page):
        """Send one fabric-wide stateful alert for the pairs or segments with a finding."""
        if not self.config.get('alert_types', {}).get('network_alerts', True):
            return True
        pairs, state, closed, told = opened
        severity, items = state.partition(":")[0], self._graded(state)
        news, told_now = self._news("_fabric", key, items, self._graded(told), {name for pair in pairs for name in pair.get("unread") or []})
        if not news and (pairs or state == told) and self._nothing_new("_fabric", key, state, told if pairs else state):
            return True
        if not pairs and not (closed and self.config.get('frequency', {}).get('send_recovery', True)):
            # Its switches left the inventory, or no recovery is wanted
            if not closed:
                self._alert_marker_file("_fabric", key, "known").unlink(missing_ok=True)
            return self.record_state_without_delivery("_fabric", key, state)
        if not self.should_send_alert("_fabric", key, state, news=bool(news)):
            return True
        title, message = titles[severity]
        return self.send_stateful_notification(
            title, (message if not pairs else message + self._pairs_text(pairs)) + f". See the {page} page.",
            "RECOVERED" if severity == "OK" else severity, "_fabric", key, state, after=told_now,
        )

    @staticmethod
    def _graded(state):
        """{name: grade} of "CRITICAL:border-01/border-02=warning,...", for _news."""
        return {name: 1 if value == "warning" else 2 for name, _, value in (
            item.partition("=") for item in state.partition(":")[2].split(",")) if name}

    def check_mlag_alerts(self):
        return self._tell_pairs("mlag", self._open_mlag_pairs(), {
            "CRITICAL": ("MLAG Pair Broken", ""),
            "WARNING": ("MLAG Pair Warning", ""),
            "OK": ("MLAG Pairs Recovered", "No MLAG pair has a finding any more"),
        }, "MLAG")

    def check_loop_alerts(self):
        return self._tell_pairs("loop", self._open_loops(), {
            "CRITICAL": ("Possible Loop", "Possible loop in "),
            "OK": ("Loops Ended", "No loop is seen any more"),
        }, "Duplicates")

    def check_mac_alerts(self):
        return self._tell_pairs("mac", self._open_macs(), {
            "CRITICAL": ("Duplicate MAC Address", "The same MAC address at a server port of two switches: "),
            "OK": ("Duplicate MAC Addresses Gone", "No MAC address is at a server port of two switches any more"),
        }, "Duplicates")

    def check_shut_port_alerts(self):
        return self._tell_pairs("port_shut", self._open_shut_ports(), {
            "CRITICAL": ("Port Shut by the Switch", "The switch itself has shut "),
            "OK": ("Ports Open Again", "No port is shut by its switch any more"),
        }, "Timeline")

    def check_discard_alerts(self):
        return self._tell_pairs("discards", self._open_discards(), {
            "CRITICAL": ("RoCE Packets Discarded", "Packets of the lossless class are discarded at "),
            "OK": ("No More Discards", "No port discards packets of the lossless class any more"),
        }, "PFC/ECN")

    def check_vni_alerts(self):
        return self._tell_pairs("evpn_vni", self._open_vnis(), {
            "CRITICAL": ("VXLAN VNI Isolated", ""),
            "OK": ("VXLAN VNIs Recovered", "No VNI is isolated any more"),
        }, "BGP")

    def check_evpn_mh_alerts(self):
        return self._tell_pairs("evpn_mh", self._open_segments(), {
            "CRITICAL": ("EVPN Multihoming Segment Critical", ""),
            "OK": ("EVPN Multihoming Segments Recovered", "No segment is critical any more"),
        }, "EVPN-MH")

    def check_duplicate_alerts(self):
        """Send one fabric-wide stateful alert for authoritative IP conflicts."""
        stats = self.get_duplicate_stats()
        if not stats:
            self.had_error = True
            return False

        active = stats["active"]
        quiesced = stats["quiesced"]
        partial = bool(stats.get("coverage_partial"))
        if active:
            severity = "CRITICAL"
            title = "Active Duplicate IP Conflicts"
        elif quiesced or partial:
            severity = "WARNING"
            title = (
                "Quiesced Duplicate IP Conflicts"
                if quiesced else "Duplicate IP Coverage Partial"
            )
        else:
            severity = "OK"
            title = "Duplicate IP Conflicts Cleared"

        state = ":".join(map(str, (
            severity, active, quiesced,
            stats.get("coverage_current"), stats.get("coverage_expected"),
            int(partial),
        )))
        if active and stats.get("active_ip_signature"):
            state += ":" + stats["active_ip_signature"]
        previous_state = self.get_alert_state("_fabric", "duplicate_ip")
        items = {**dict.fromkeys(stats.get("active_ips") or (), 2), **({"quiesced": 1} if quiesced else {}), **({"partial": 1} if partial else {})}
        news, told_now = set(), None
        if stats.get("active_ips") or not active:
            news, told_now = self._news("_fabric", "duplicate_ip", items, items if state == previous_state else None)
            if items and not news and self._nothing_new("_fabric", "duplicate_ip", state, previous_state):
                return True

        if severity == "OK":
            # Inventory growth and shrinkage change the coverage counts,
            # but a healthy-to-healthy transition closes no incident.
            if not self._state_severity_rank(previous_state):
                return self.record_state_without_delivery(
                    "_fabric", "duplicate_ip", state
                )
            if previous_state.startswith("WARNING:0:0:"):
                title = "Duplicate IP Coverage Restored"
        if not self.should_send_alert("_fabric", "duplicate_ip", state, news=bool(news)):
            return True

        coverage = (
            f"{stats.get('coverage_current')}/{stats.get('coverage_expected')}"
        )
        # What nobody was told of stands first
        names = sorted(stats.get("active_ips") or (), key=lambda name: name not in news)
        message = (
            f"Active duplicate IP conflicts: {active}{f' ({self._names_text(names)})' if names else ''}; "
            f"quiesced conflicts: {quiesced}; collection coverage: {coverage}."
        )
        if severity == "OK":
            send_recovery = self.config.get('frequency', {}).get(
                'send_recovery', True
            )
            if not send_recovery:
                return self.record_state_without_delivery(
                    "_fabric", "duplicate_ip", state
                )
            notification_severity = "RECOVERED"
        else:
            notification_severity = severity

        return self.send_stateful_notification(
            title, message, notification_severity, "_fabric",
            "duplicate_ip", state, after=told_now,
        )

    def _domain_ran(self, domain):
        """The local analyzers are optional: pre-upgrade manifests (and scoped
        runs) simply do not list them, which is not an error."""
        run_manifest = getattr(self, "run_manifest", None)
        return (isinstance(run_manifest, dict) and domain in map(str, run_manifest.get("analyses", []) or [])
                and domain not in run_manifest.get("skipped", []))

    def _load_domain_summary(self, filename):
        """Load one summary/<domain>-summary.json; None when absent/invalid."""
        path = self.monitor_results / "summary" / filename
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _critical_ports(self, domain, stats):
        """The critical ports of a report by name; none when the page and its summary are not of one run."""
        names = (self._load_domain_summary(f"{domain}-summary.json") or {}).get("critical_names") or []
        return names if len(names) == (stats or {}).get("critical", 0) else []

    def _domain_collection_status(self, stats, reporting_key):
        """Reconcile coverage and summary freshness before clearing alerts."""
        status = stats.get("collection_status", "unavailable")
        if not isinstance(status, str):
            return "unavailable"
        try:
            generated_at = stats.get("generated_at")
            if generated_at is not None:
                age = time.time() - float(generated_at)
                if (not math.isfinite(age) or age < -300
                        or age > self.get_data_max_age_seconds()):
                    return "stale"
            if status == "current":
                if int(stats.get("devices_stale") or 0) or int(stats.get("devices_missing") or 0):
                    return "partial"
                expected = stats.get("devices_expected")
                reporting = stats.get(reporting_key)
                if expected is not None or reporting is not None:
                    if expected is None or reporting is None:
                        return "unavailable"
                    if int(expected) <= 0 or int(reporting) <= 0:
                        return "unavailable"
                    if int(reporting) != int(expected):
                        return "partial"
        except (TypeError, ValueError, OverflowError):
            return "unavailable"
        return status

    @staticmethod
    def _partial_coverage_note(stats, reporting_key):
        """What a message built on a partial collection has not seen."""
        try:
            reporting, expected = int(stats[reporting_key]), int(stats["devices_expected"])
        except (KeyError, TypeError, ValueError):
            return " Coverage is partial."
        if reporting < expected:
            return f" Only {reporting} of {expected} devices were collected."
        return " Coverage is partial: some links could not be compared."

    @staticmethod
    def _names_text(names, shown=3):
        return ", ".join(names[:shown]) + (f" (+{len(names) - shown} more)" if len(names) > shown else "")

    def _open_routes_text(self, stats):
        """The route losses that are not over, with their VRFs: "1 VRF without BGP routes (leaf-04 infra)"."""
        parts = []
        for kind, one, more in (("bgp-lost", "VRF without its BGP routes", "VRFs without their BGP routes"),
                                ("vrf-disappeared", "VRF disappeared", "VRFs disappeared"),
                                ("route-drop", "route table shrank within 24h", "route tables shrank within 24h")):
            names = [f"{loss.get('device')} {loss.get('vrf')}" for loss in stats.get("open_losses") or []
                     if loss.get("kind") == kind]
            if names:
                parts.append(f"{len(names)} {more if len(names) > 1 else one} ({self._names_text(names)})")
        return "; ".join(parts)

    @staticmethod
    def _lost_routes(stats):
        """{"leaf-04 infra": 2} of the VRFs with a loss that is not over, 1 for a table that only shrank."""
        losses = sorted((loss.get("kind") != "route-drop", f"{loss.get('device')} {loss.get('vrf')}") for loss in stats.get("open_losses") or [])
        return {name: 1 + gone for gone, name in losses}

    def check_routes_alerts(self):
        """Fabric-wide stateful alert for lost routes / disappeared VRFs, until they are back."""
        stats = self._load_domain_summary("routes-summary.json")
        if not stats:
            self.had_error = True
            return False
        drops = int(stats.get("route_drops_open") or 0)
        vrf_losses = int(stats.get("vrfs_disappeared_open") or 0)
        stale = int(stats.get("devices_stale") or 0)
        coverage = self._domain_collection_status(stats, "devices_reporting")
        waiting = stats.get("unverified_hosts")
        if (coverage not in {"current", "partial"}
                or (coverage != "current" and not (drops or vrf_losses)
                    and not isinstance(waiting, list))):
            print(f"    ⚠️ Preserving route alert state: collection is {coverage}")
            self.had_error = True
            return False
        if waiting and not (drops or vrf_losses):
            # Only the devices that lost routes can keep the alarm open.
            print(f"    ⚠️ Preserving route alert state: awaiting {', '.join(waiting[:5])}")
            return True
        # The losses told since the last recovery, and when. That some of them
        # are over is no new alarm; one that was given up while its switch could
        # not be read, and is there again after the recovery, is one.
        counted = dict.fromkeys(stats.get("counted_events") or (), int(time.time()))
        marker = counted and self._alert_marker_file("_fabric", "routes", "told")
        try:
            told = {loss: int(at) for loss, at in json.loads(marker.read_text()).items()} if counted else None
        except (OSError, ValueError, TypeError, AttributeError):
            told = None  # nothing told yet, or by a version that kept only the newest
        # Each loss is an event of its own; of a VRF that was just told it is the same fault
        lost = self._lost_routes(stats)
        news, told_now = self._news("_fabric", "routes", lost, lost if told is not None and counted.keys() <= told.keys() else None)
        if drops or vrf_losses:
            severity = "CRITICAL"
            title = "Route Table Anomalies"
        else:
            severity = "OK"
            title = ("Route Tables Stable" if coverage == "current" and not stats.get("given_up")
                     else "Route Table Anomalies Cleared")
        counts = ":".join(map(str, (severity, drops, vrf_losses, stale)))
        batch = stats.get("latest_event_id") or ""
        state = counts + (":" + batch if batch else "")
        previous_state = self.get_alert_state("_fabric", "routes")
        previous = previous_state.split(":", 4)
        old_counts = ":".join(previous[:4])
        old_batch, _, history = (previous[4] if len(previous) == 5 else "").partition(":")
        if batch and previous[0] == severity and severity != "OK":
            # A correction can withdraw the latest drop and expose a
            # previously notified batch. Carry successful IDs in the same
            # atomic state write, never on a throttled or failed attempt.
            now = int(time.time())
            delivered = {}
            for entry in history.split(","):
                stamp, _, ident = entry.partition("/")
                # An open loss counts for a week and can be the newest again
                if ident and stamp.isdecimal() and len(stamp) <= 12 and now - int(stamp) <= 8 * 86400:
                    delivered[ident] = int(stamp)
            if old_batch:
                delivered[old_batch] = now
            if told is not None:
                if counted.keys() <= told.keys() and not news:
                    return True
            elif batch in delivered or stats.get("legacy_event_id") in delivered:
                return not counted or self._atomic_write_state(marker, json.dumps(counted))
            if delivered:
                # Bounded by the analyzer's 2,000 retained route events.
                state += ":" + ",".join(
                    f"{stamp}/{ident}" for ident, stamp in list(delivered.items())[-2000:])
        if severity == "OK" and previous[0] in ("OK", "UNKNOWN"):
            # The number of uncollected devices changes nothing here.
            return self.record_state_without_delivery(
                "_fabric", "routes", state
            )
        if (told is None and old_batch == batch
                and self._only_counts_decreased(old_counts, counts)):
            # A loss is over, or left the 24 hour window; nothing new happened.
            return self.record_state_without_delivery(
                "_fabric", "routes", state
            )
        if lost and previous[0] == severity and not news:
            return True
        if not self.should_send_alert("_fabric", "routes", state, news=bool(news)):
            return True
        given_up = ", ".join(f"{len(names)} {what} ({self._names_text(names)})" for what, names in (
            (what, [f"{loss.get('device')} {loss.get('vrf')}" for loss in stats.get("given_up") or [] if loss.get("kind") == kind])
            for kind, what in (("bgp-lost", "without BGP routes for a week"), ("vrf-disappeared", "gone for a day"),
                               ("vrf-deleted", "in the configuration of no switch any more"))) if names)
        message = (
            f"{self._open_routes_text(stats) or ('Not back and no longer counted: ' + given_up if given_up else 'No VRF is without its routes')}; "
            f"stale device collections: {stale}; total routes: "
            f"{stats.get('total_routes')}. See the Routes analysis page."
        )
        if coverage != "current":
            message += self._partial_coverage_note(stats, "devices_reporting")
        if severity == "OK":
            if not self.config.get('frequency', {}).get('send_recovery', True):
                return self.record_state_without_delivery(
                    "_fabric", "routes", state
                )
            notification_severity = "RECOVERED"
        else:
            notification_severity = severity
        return self.send_stateful_notification(
            title, message, notification_severity, "_fabric", "routes", state,
            after=lambda sent: told_now(sent) and counted and self._atomic_write_state(marker, json.dumps({
                # An open loss counts for a week
                **{loss: at for loss, at in (told or {}).items()
                   if severity == previous[0] and time.time() - at <= 8 * 86400}, **counted})),
        )

    def check_config_drift_alerts(self):
        """Fabric-wide stateful alert for device configuration changes."""
        stats = self._load_domain_summary("config-drift-summary.json")
        if not stats:
            self.had_error = True
            return False
        changed = int(stats.get("changed_24h") or 0)
        missing = int(stats.get("devices_missing") or 0)
        severity = "WARNING" if changed else "OK"
        counts = f"{severity}:{changed}:{missing}"
        batch = stats.get("latest_event_id") or ""
        state = counts + (":" + batch if changed and batch else "")
        # Config changes are discrete events, not an outage that recovers:
        # the cleared state is always recorded silently.
        if severity == "OK":
            return self.record_state_without_delivery(
                "_fabric", "config_drift", state
            )
        previous = self.get_alert_state("_fabric", "config_drift").split(":", 3)
        old_counts = ":".join(previous[:3])
        old_batch = previous[3] if len(previous) == 4 else ""
        if batch and old_batch == batch and previous[0] == severity:
            return True
        if old_batch == batch and self._only_counts_decreased(old_counts, counts):
            # A change left the 24 hour window; nothing new happened.
            return self.record_state_without_delivery(
                "_fabric", "config_drift", state
            )
        if not self.should_send_alert("_fabric", "config_drift", state):
            return True
        message = (
            f"Configuration changed on {changed} device(s) within the last "
            f"24h; devices without a collected config: {missing}. "
            "See the Config-Drift analysis page for diffs."
        )
        return self.send_stateful_notification(
            "Device Configuration Changed", message, "WARNING", "_fabric",
            "config_drift", state,
        )

    LINK_FAULTS = (("mtu-mismatch", "MTU mismatch", "MTU mismatches"), ("speed-mismatch", "speed mismatch", "speed mismatches"),
                   ("fec-mismatch", "FEC mismatch", "FEC mismatches"),
                   ("vlan-missing", "port without a VLAN of its configuration", "ports without a VLAN of their configuration"),
                   ("not-the-same", "setting that is not the same everywhere", "settings that are not the same everywhere"),
                   ("used-twice", "address that is used twice", "addresses that are used twice"))
    LINK_WARNINGS = (("autoneg-mismatch", "autoneg mismatch", "autoneg mismatches"),
                     ("config-mtu-mismatch", "port with another MTU than configured", "ports with another MTU than configured"))
    MAINTENANCE = (("maintenance-mode", "switch in maintenance mode", "switches in maintenance mode"),)
    # A switch that does otherwise than its own configuration says; each finding has its own grade
    OWN = tuple((check, one, more) for check, (_page, one, more) in not_as_configured.CHECKS.items())
    # These are of switches and not of links, and can stand for weeks
    STANDING = {*not_as_configured.CHECKS, "not-the-same", "used-twice", "maintenance-mode"}

    @staticmethod
    def _open_links(stats):
        """The checks of Fabric Check that are open, those that await a reading as well, the newest first."""
        since = {json.dumps([kind, ends]): at for kind, ends, at in stats.get("open_since") or []}
        return sorted(sorted(stats.get("open_checks") or []), key=lambda check: -since.get(json.dumps(check), 0))

    @staticmethod
    def _link_text(ends):
        return " ↔ ".join(f"{host}/{port}" for host, port in ends)

    def _links_of(self, stats, kind, severity=None):
        """The open links of a kind, like "leaf-01/swp1 ↔ spine-01/swp3", "leaf-02/swp21 VLAN 102" or "spine-03 since 00:19"; those
        of one *severity* where each has its own."""
        if kind == "maintenance-mode":
            since = {ends[0][0]: at for found, ends, at in stats.get("open_since") or [] if found == kind}
            return [f"{host} since {time.strftime('%H:%M' if time.time() - since.get(host, 0) < 86400 else '%d %b %H:%M', time.localtime(since.get(host, 0)))}"
                    for host in dict.fromkeys(ends[0][0] for found, ends in self._open_links(stats) if found == kind)]
        if kind in ("not-the-same", "used-twice"):
            details = {(device.casefold(), name): detail for device, name, detail in stats.get("disagreements") or []}
            return [details.get(tuple(ends[0]), self._link_text(ends)) for found, ends in self._open_links(stats) if found == kind]
        if kind in not_as_configured.CHECKS:
            told = {(check, device.casefold(), name): (its, f"{device} {text}") for check, device, name, its, text in stats.get("own_faults") or []}
            rows = [told.get((kind, *ends[0]), ("warning", " ".join(ends[0]))) for found, ends in self._open_links(stats) if found == kind]
            return [text for its, text in rows if severity in (None, its)]
        lacking = stats.get("vlans_lacking") or {}
        vlans = lambda ends: lacking.get(" ".join(ends[0]), "") if kind == "vlan-missing" else ""
        return [self._link_text(ends) + (f" VLAN{'' if vlans(ends).isdigit() else 's'} {vlans(ends)}" if vlans(ends) else "")
                for found, ends in self._open_links(stats) if found == kind]

    def _graded_links(self, stats, checks):
        """[(check, grade)] for the memory: 2 for a critical one, and one more each time that the VLANs a port lacks have doubled."""
        lacking, critical = stats.get("vlans_lacking") or {}, {kind for kind, *_words in self.LINK_FAULTS}
        worst = {(check, device.casefold(), name) for check, device, name, severity, _text in stats.get("own_faults") or [] if severity == "critical"}
        def vlans(ends):
            # "102,110-150 (+2 more)"
            text, _, more = str(lacking.get(" ".join(ends[0]), "")).partition(" (+")
            return sum(int(last or first) - int(first) + 1 for first, last in re.findall(r"(\d+)(?:-(\d+))?", text)) + int(more.partition(" ")[0] or 0)
        return [((kind, ends), 1 + max(1, vlans(ends).bit_length()) if kind == "vlan-missing" else
                 2 if kind in critical or (kind, *ends[0]) in worst else 1) for kind, ends in checks]

    def _open_links_text(self, stats, kinds=LINK_FAULTS, severity=None):
        """The links whose ends do not match: "1 MTU mismatch (leaf-01/swp1 ↔ spine-01/swp3)"."""
        parts = []
        for kind, one, more in kinds:
            links = self._links_of(stats, kind, severity)
            if links:
                parts.append(f"{len(links)} {more if len(links) > 1 else one} ({self._names_text(links)})")
        return "; ".join(parts)

    def check_fabric_check_alerts(self):
        """Two fabric-wide stateful alerts: for the links, and for what the switches do otherwise than their configuration.

        The end of one finding among several is not told. Beside a route that somebody typed by hand, and that stands
        for weeks, nobody heard that a link is right again.
        """
        stats = self._load_domain_summary("fabric-check-summary.json")
        if not stats:
            self.had_error = True
            return False
        standing = [check for check in stats.get("open_checks") or [] if check[0] in self.STANDING]
        links = {**stats, "maintenance_modes": 0, "config_faults": 0, "not_as_configured": 0}
        if "open_checks" in stats:
            links["open_checks"] = [check for check in stats["open_checks"] if check[0] not in self.STANDING]
        told = self._tell_fabric_check(links, "fabric_check")
        if not standing and self.get_alert_state("_fabric", "fabric_switches") == "UNKNOWN":
            return told
        return self._tell_fabric_check({**stats, "open_checks": standing, "links_open": bool(links.get("open_checks")), **dict.fromkeys((
            "mtu_mismatches", "speed_mismatches", "fec_mismatches", "autoneg_mismatches", "config_mtu_mismatches", "vlans_missing", "unverified_checks"), 0)},
            "fabric_switches") and told

    def _tell_fabric_check(self, stats, key):
        mtu = int(stats.get("mtu_mismatches") or 0)
        speed = int(stats.get("speed_mismatches") or 0)
        fec = int(stats.get("fec_mismatches") or 0)
        autoneg = int(stats.get("autoneg_mismatches") or 0)
        config = int(stats.get("config_mtu_mismatches") or 0)
        coverage = self._domain_collection_status(stats, "devices_covered")
        if "wiring_current" in stats:
            sampled = stats.get("wiring_sample_at")
            if (stats["wiring_current"] is not True or type(sampled) not in (int, float)
                    or not -300 <= time.time() - sampled <= 2 * 3600):
                coverage = "stale"
        maintenance = self._links_of(stats, "maintenance-mode")
        findings = (mtu or speed or fec or autoneg or config or stats.get("vlans_missing") or stats.get("maintenance_modes")
                    or stats.get("config_faults") or stats.get("not_as_configured"))
        if (coverage not in {"current", "partial"}
                or (coverage != "current" and not findings
                    and "open_checks" not in stats)):
            print(f"    ⚠️ Preserving fabric-check alert state: collection is {coverage}")
            self.had_error = True
            return False
        # A fault can move between cables without changing any total. The
        # analyzer canonicalizes both LLDP directions to the same endpoints.
        checks = sorted(stats.get("open_checks") or [])
        if checks and not findings:
            # Only the links that opened the alarm can keep it open.
            print("    ⚠️ Preserving fabric-check alert state: "
                  f"{len(checks)} link check(s) await a reading")
            return True
        pending = int(stats.get("unverified_checks") or 0)
        vlans = self._links_of(stats, "vlan-missing")
        critical_open = any(grade > 1 for _check, grade in self._graded_links(stats, checks))
        found = {kind for kind, _ends in checks}
        of_switches = ("Switch Not as Configured" if found & {*not_as_configured.CHECKS} else "Configurations Disagree" if found & {"not-the-same", "used-twice"}
                       else "Switch in Maintenance Mode")
        if mtu or speed or fec or critical_open:
            severity = "CRITICAL"
            title = (of_switches if key == "fabric_switches" else
                     "Fabric Link Mismatches" if len(checks) > len(vlans) or not vlans else "VLAN Missing on a Port")
        elif autoneg or config or maintenance or stats.get("not_as_configured"):
            severity = "WARNING"
            title = of_switches if key == "fabric_switches" else "Fabric Link Warnings"
        else:
            severity = "OK"
            title = ("Fabric Links Consistent" if coverage == "current"
                     else "Fabric Link Mismatches Cleared")
        state = ":".join(map(str, (severity, mtu, speed, fec, autoneg, config)))
        if checks:
            state += ":" + json.dumps(checks, separators=(",", ":"))
        previous_state = self.get_alert_state("_fabric", key)
        graded = lambda found: {json.dumps(check): grade for check, grade in self._graded_links(stats, found)}
        try:
            told_checks = json.loads(previous_state.split(":", 6)[6])
            before = graded(told_checks)
        except (IndexError, ValueError):
            told_checks, before = [], {}
        news, told_now = self._news("_fabric", key, graded(checks), before)
        if severity == "OK" and (previous_state == "UNKNOWN" or stats.get("checks_retired")):
            # A device or configured MTU rule left scope. No measurement
            # verified a repair of the old cable.
            return self.record_state_without_delivery(
                "_fabric", key, state
            )
        if checks and not news and self._state_severity_rank(previous_state) and self._nothing_new("_fabric", key, state, previous_state):
            return True
        if not self.should_send_alert("_fabric", key, state, news=bool(news)):
            return True
        rest = "" if stats.get("links_open") else ", and no link that is up has a finding of Fabric Check"
        kinds = (*self.LINK_FAULTS, *self.OWN, *self.LINK_WARNINGS, *self.MAINTENANCE)
        numbers = {"mtu-mismatch": mtu, "speed-mismatch": speed, "fec-mismatch": fec, "autoneg-mismatch": autoneg,
                   "config-mtu-mismatch": config, "vlan-missing": int(stats.get("vlans_missing") or 0)}
        message = (self._open_links_text(stats, kinds)
                   # A report of before 0.1.84 has the numbers alone
                   or "; ".join(f"{numbers[kind]} {one if numbers[kind] == 1 else more}" for kind, one, more in kinds if numbers.get(kind))
                   or "No link that is up has a finding of Fabric Check") + ". See the Fabric-Check analysis page."
        if vlans and len(vlans) == len(checks):
            message = (f"{self._names_text(vlans)}: configured, and not on the port{'s'[:len(vlans) > 1]}. " + (
                "The hosts behind them do not reach those VLANs" if len(vlans) > 1 else
                f"The host behind it does not reach {'those VLANs' if ' VLANs ' in vlans[0] else 'that VLAN'}")
                + ". See the Fabric-Check analysis page.")
        elif checks and {kind for kind, _ends in checks} == {"maintenance-mode"}:
            message = (f"{self._names_text(maintenance)}: in maintenance mode. The other switches route around "
                       f"{'them' if len(maintenance) > 1 else 'it'}, or the ports are shut, until somebody switches it off. "
                       "See the Fabric-Check analysis page.")
        elif checks:
            if pending:
                message += f" {pending} previous mismatch(es) still await recheck."
        elif {kind for kind, _ends in told_checks} == {"vlan-missing"}:
            ports = [self._link_text(ends) for _kind, ends in told_checks]
            title = "VLAN Back on the Port"
            message = (f"{self._names_text(ports)} {'have the VLANs of their' if len(ports) > 1 else 'has the VLANs of its'} "
                       "configuration again, and no other link that is up has a finding of Fabric Check. See the Fabric-Check analysis page.")
        elif {kind for kind, _ends in told_checks} == {"maintenance-mode"}:
            hosts = list(dict.fromkeys(ends[0][0] for _kind, ends in told_checks))
            title = "Maintenance Mode Over"
            message = (f"{self._names_text(hosts)} {'are' if len(hosts) > 1 else 'is'} no longer in maintenance mode{rest}. "
                       "See the Fabric-Check analysis page.")
        elif told_checks and {kind for kind, _ends in told_checks} <= {*not_as_configured.CHECKS}:
            hosts = list(dict.fromkeys(ends[0][0] for _kind, ends in told_checks))
            title = "Switch as Configured Again"
            message = (f"{self._names_text(hosts)} {'do' if len(hosts) > 1 else 'does'} what {'their' if len(hosts) > 1 else 'its'} own configuration says again{rest}. "
                       "See the Fabric-Check analysis page.")
        elif key == "fabric_switches":
            title = "Switches as Configured Again"
            message = f"No switch does otherwise than its configuration or the other switches{rest}. See the Fabric-Check analysis page."
        if coverage != "current":
            message += self._partial_coverage_note(stats, "devices_covered")
        if severity == "OK":
            if not self.config.get('frequency', {}).get('send_recovery', True):
                return self.record_state_without_delivery(
                    "_fabric", key, state
                )
            notification_severity = "RECOVERED"
        else:
            notification_severity = severity
        return self.send_stateful_notification(
            title, message, notification_severity, "_fabric",
            key, state, after=told_now,
        )

    def should_send_summary_alert(self, current_signature, *,
                                  include_schedule=True,
                                  force_metric_change=False,
                                  severity_rank=None, due=True):
        """Check if summary should be sent based on changes, metric deltas, or schedule

        *due*: the change is no thing that comes and goes and was told (_summary_due). "news" is
        told also when the last summary said the same: it was over in between.
        """
        retry_interval = self.get_frequency_seconds('retry_interval_minutes', 5)
        last_attempt = self._read_marker_time(
            "network_summary", "last_summary", "attempt"
        )
        if self._within(last_attempt, retry_interval):
            return False

        last_signature = self.get_alert_state("network_summary", "last_summary")
        
        # Send if summary state changed or a change_threshold metric delta tripped
        if (current_signature != last_signature or due == "news") and due or force_metric_change:
            # A changed summary waits out the same throttle as every other
            # alert unless the overall state got worse. The change is not
            # lost: the stored signature stays the delivered one.
            try:
                last_rank = int(self.get_alert_state(
                    "network_summary", "last_summary_rank"))
            except (TypeError, ValueError):
                last_rank = None
            escalated = (severity_rank is None or last_rank is None
                         or severity_rank > last_rank)
            if not escalated and self._within(
                    self._read_marker_time(
                        "network_summary", "last_summary", "timestamp"),
                    self._repeat_seconds()):
                return False
            return True
            
        # Send if a daily or weekly scheduled slot was reached and not yet sent
        if include_schedule:
            due_slot = self.due_summary_slot()
            if due_slot is not None:
                last_summary_time = self.get_alert_state("network_summary", "last_summary_time")

                if due_slot != last_summary_time:
                    return True

            due_weekly = self.due_weekly_slot()
            if due_weekly is not None:
                last_weekly = self.get_alert_state("network_summary", "last_weekly_report")
                if due_weekly != last_weekly:
                    return True

        return False

    def get_device_hardware_status(self, device):
        """Get hardware health status for a device from JSON history"""
        try:
            # Read from processed hardware_history.json
            hardware_history_file = self.monitor_results / "hardware_history.json"
            if not hardware_history_file.exists():
                return "unknown"
                
            with open(hardware_history_file, 'r') as f:
                hardware_data = json.load(f)
            
            # Get latest hardware entry for this device
            device_history = hardware_data.get("hardware_history", {}).get(device, [])
            if device_history and len(device_history) > 0:
                latest_entry = device_history[-1]  # Get most recent entry
                overall_grade = latest_entry.get("overall_grade", "UNKNOWN")
                return overall_grade.lower()
            
            return "unknown"
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as e:
            print(f"    ❌ Error reading hardware status for {device}: {e}")
            self.had_error = True
            return "unknown"

    def _load_log_summary(self):
        """Read and validate log_summary.json once per run; cache the result.

        A corrupt or structurally invalid summary must fail loudly (had_error)
        rather than silently disabling log alerting fabric-wide.  A summary that
        is simply not 'current' (collection unavailable) is a legitimate skip.
        """
        if self._log_summary_loaded:
            return self._log_summary_data
        self._log_summary_loaded = True
        self._log_summary_data = None

        summary_file = self.monitor_results / "log_summary.json"
        if not summary_file.exists():
            return None
        try:
            with open(summary_file, 'r') as f:
                summary_data = json.load(f)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            print(f"    ❌ Error reading log summary: {exc}")
            self.had_error = True
            return None

        if not isinstance(summary_data, dict):
            print("    ❌ log_summary.json is not an object")
            self.had_error = True
            return None

        # Only 'current' telemetry reflects live device state; an unavailable
        # collection is a legitimate skip, not a corrupt-file error.
        if summary_data.get("collection_status") != "current":
            print("    ⚠️ log_summary.json has no current device telemetry")
            return None

        device_counts = summary_data.get("device_counts")
        if not isinstance(device_counts, dict):
            print("    ❌ log_summary.json has invalid device_counts")
            self.had_error = True
            return None

        self._log_summary_data = summary_data
        return summary_data

    def get_device_log_counts(self, device):
        """Get log severity counts for a device from the validated summary"""
        summary_data = self._load_log_summary()
        if not summary_data:
            return None

        device_counts = summary_data.get("device_counts", {}).get(device)
        if not isinstance(device_counts, dict):
            return None
        return {
            "critical": device_counts.get("critical", 0),
            "warnings": device_counts.get("warning", 0),
            "errors": device_counts.get("error", 0),
            "info": device_counts.get("info", 0),
            "everyday": sum(((summary_data.get("everyday") or {}).get(device) or {}).values()),
        }

    def _load_bgp_current_stats(self):
        """Parse bgp_history.json once per run; cache its stats or failure."""
        if self._bgp_history_loaded:
            return self._bgp_current_stats, self._bgp_history_error
        self._bgp_history_loaded = True
        bgp_history_file = self.monitor_results / "bgp_history.json"
        if not bgp_history_file.exists():
            return None, None
        try:
            with open(bgp_history_file, 'r') as f:
                bgp_data = json.load(f)
            if not isinstance(bgp_data, dict):
                raise ValueError("BGP history root must be an object")
            current_stats = bgp_data.get("current_bgp_stats", {})
            if not isinstance(current_stats, dict):
                raise ValueError("current_bgp_stats must be an object")
            # Same single parse also indexes the sparse session-flap and
            # update-storm events (absent in pre-upgrade history files).
            flap_events = bgp_data.get("flap_events", {})
            if not isinstance(flap_events, dict):
                raise ValueError("flap_events must be an object")
            update_storms = bgp_data.get("update_storms", {})
            if not isinstance(update_storms, dict):
                raise ValueError("update_storms must be an object")
            self._bgp_flap_events = flap_events
            self._bgp_update_storms = update_storms
            self._bgp_current_stats = current_stats
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self._bgp_history_error = exc
        return self._bgp_current_stats, self._bgp_history_error

    def get_device_bgp_status(self, device):
        """Get BGP status for a device from processed summary"""
        # Read from processed bgp_history.json (parsed once per run).
        current_stats, load_error = self._load_bgp_current_stats()
        if load_error is not None:
            print(f"    ❌ Error reading BGP status for {device}: {load_error}")
            self.had_error = True
            return "unknown"
        if current_stats is None:
            return "unknown"
        try:
            # Get latest BGP stats for this device. Older files may not contain
            # data_status; those remain compatible and are treated as current.
            device_bgp = current_stats.get(device, {})
            if device_bgp and not isinstance(device_bgp, dict):
                raise ValueError(f"invalid BGP status record for {device}")
            if device_bgp:
                data_status = device_bgp.get("data_status", "current")
                if data_status in {"stale", "unknown"}:
                    return data_status
                critical_neighbors = int(
                    device_bgp.get("critical_neighbors", 0) or 0
                )
                warning_neighbors = int(
                    device_bgp.get("warning_neighbors", 0) or 0
                )
                down = int(device_bgp.get("down_neighbors", 0) or 0)
                peers = device_bgp.get("neighbors")
                # Those whose other end is still to come count neither way
                waiting = int(device_bgp.get("waiting_neighbors", 0) or 0)
                all_established = (
                    isinstance(peers, list) and bool(peers)
                    and int(device_bgp.get("total_neighbors", len(peers))) == len(peers)
                    and int(device_bgp.get("established_neighbors", len(peers))) + waiting == len(peers)
                    and all(
                        isinstance(n, dict) and (n.get("not_up_yet") or str(n.get("state", "")).lower()
                        in {"established", "bgpstate.established"}) for n in peers
                    )
                )
                if "flap_only_warnings" in device_bgp:
                    # The analyzer grades established sessions as at most
                    # warning, even when their separate flap alarm is critical.
                    warning_neighbors -= int(device_bgp["flap_only_warnings"])
                elif not down and all_established:
                    # Older snapshots lack a per-issue breakdown. Only discount
                    # flaps when every peer is known to be established.
                    critical, warning = self._bgp_flap_only_neighbors(device_bgp)
                    warning_neighbors -= warning + max(0, critical - critical_neighbors)
                    critical_neighbors -= critical
                if critical_neighbors > 0 or (down and "critical_neighbors" not in device_bgp):
                    return "critical"
                if device_bgp.get("unresolved_neighbors"):
                    return "unknown"
                if warning_neighbors > 0 or down > 0:
                    return "warning"
                if (device_bgp.get("retired_down_neighbors") or
                        (device_bgp.get("removed_sessions") and
                         self.get_alert_state(device, "bgp_neighbors") in {"WARNING", "CRITICAL"})):
                    return "retired"
                # A zero count alone cannot prove that every peer is back.
                if data_status == "current" and all_established:
                    return "established"
                return "unknown"

            return "unknown"
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(f"    ❌ Error reading BGP status for {device}: {exc}")
            self.had_error = True
            return "unknown"

    def _lost_grade(self, neighbor):
        """2 for a neighbor of _lost_neighbors() that is down for the grace period, 1 before that: as the
        analysis judged it, some minutes ago. By the time of now "warning" was told of one that the next
        scan called critical, and nobody was told that."""
        if neighbor[3] in ("critical", "warning"):
            return 2 if neighbor[3] == "critical" else 1
        try:
            grace = float(self.config["thresholds"]["network"]["bgp_down_minutes"])
        except (KeyError, TypeError, ValueError):
            grace = 5
        minutes = self._minutes_down(neighbor)
        return 1 if minutes is not None and minutes < grace else 2

    def _bgp_items(self, device, state, silent=True):
        """{name: grade} of what is wrong with the sessions, for _news: 2 for one that is down for the grace period."""
        items = {f"{vrf}/{where}": self._lost_grade(neighbor) for (vrf, where), neighbor in self._lost_neighbors(device).items()}
        if silent:
            items.update({f"{vrf}/{where} {family}": 1 for vrf, where, family, *_ in self._silent_neighbors(device)})
            items.update({f"{vrf}/{where} BFD": 1 for vrf, where, *_ in self._without_bfd(device)})
        if state == "CRITICAL" and 2 not in items.values():
            return dict.fromkeys(items or [""], 2)
        return items or {"": 1}

    def _bgp_message_due(self, device, state, silent=True):
        """(due, after): when something is wrong that no message of this outage named.

        One that comes and goes is told once, and one that was a warning is told once more when
        it is critical. ``after`` keeps the names when the message is out.
        """
        items = self._bgp_items(device, state, silent)
        said, told = int(self._state_severity_rank(self.get_alert_state(device, "bgp_neighbors"))), None
        if said and not self._alert_marker_file(device, "bgp_neighbors", "known").is_file():
            # An outage that a version before this one reported, and kept no names: what was down at that time
            age = (time.time() - (self._read_marker_time(device, "bgp_neighbors", "timestamp") or time.time())) // 60
            later = {f"{vrf}/{where}" for (vrf, where), neighbor in self._lost_neighbors(device).items() if self._newest_first(neighbor) < age}
            told = {name: min(grade, said) for name, grade in items.items() if " " not in name and name not in later}
        news, told_now = self._news(device, "bgp_neighbors", items, told)
        # What went down a moment ago is told when it lasts
        brief = {name for name, grade in items.items() if grade == 1 and " " not in name and name} if state == "CRITICAL" else set()
        if not news - brief:
            # Those that were lost for longer are back, and a warning stays: that takes the place of the outage
            over = (state == "WARNING" and self.get_alert_state(device, "bgp_neighbors") == "CRITICAL"
                    and 2 not in items.values() and not self._end_waits(device, "bgp_neighbors", state))
            return over and self.should_send_alert(device, "bgp_neighbors", state), told_now
        return self.should_send_alert(device, "bgp_neighbors", state, news=True), lambda sent: told_now(
            sent, {name: grade for name, grade in items.items() if name not in brief})

    @staticmethod
    def _is_lost(peer):
        return not (peer.get("admin_down") or peer.get("not_up_yet")
                    or str(peer.get("state") or "unknown").lower().rpartition(".")[2] in ("established", "unknown"))

    def _lost_neighbors(self, device):
        """{(VRF, port or address): (peer, where, down since, health)} of the sessions that are down and not shut."""
        lost = {}
        for peer in self._sessions(device):
            if self._is_lost(peer):
                vrf, where, name, place = self._session_names(peer)
                # One row per address family
                lost.setdefault((vrf, where), (name, place, peer.get("down_since"), peer.get("health")))
        return lost

    def _shut_there(self, device, name):
        """" (shut down on leaf-03)" for a neighbor of *device*, the switch *name*, where somebody has shut the session
        at that end. Only when each of the sessions of the two that is down there is one of these."""
        with_each_other = lambda here, there: [peer for peer in self._sessions(here) if self._session_names(peer)[2].lower() == there.lower()
                                               and not str(peer.get("state", "")).lower().endswith("established")]
        down, lost = with_each_other(name, device), with_each_other(device, name)
        return f" (shut down on {name})" if (down and all(peer.get("admin_down") for peer in down)
                                             or lost and all(peer.get("shut_there") for peer in lost)) else ""

    def _no_bfd_there(self, device, name):
        """Whether the switch *name* was read and has no BFD for its sessions with *device*: it never comes up then."""
        sessions = [peer for peer in self._sessions(name) if self._session_names(peer)[2].lower() == device.lower()]
        return bool(sessions) and not any(peer.get("bfd") for peer in sessions)

    def _sessions(self, device):
        device_bgp = (self._bgp_current_stats or {}).get(device)
        return [peer for peer in (device_bgp.get("neighbors") if isinstance(device_bgp, dict) else None) or [] if isinstance(peer, dict)]

    @staticmethod
    def _session_names(peer):
        """(VRF, port or address, the name of the neighbor, where it is: "swp1, VRF red")"""
        # "spine-03(swp1)" names the host, "swp1" and "192.0.2.1" do not
        named, host, _ = str(peer.get("neighbor_name") or "").partition("(")
        where = str(peer.get("interface") or named)
        name = str(peer.get("peer_hostname") or (named if host else ""))
        vrf = peer.get("vrf") or "default"
        return vrf, where, name or where, ", ".join(([where] if name else []) + ([f"VRF {vrf}"] if vrf != "default" else []))

    def _silent_neighbors(self, device, over=False):
        """[(VRF, port or address, family, peer, where, prefixes before, since)] of the established sessions that bring
        no prefixes any more, the newest first. With *over* those that stopped counting today, after a week."""
        now, rows, found = time.time(), self._sessions(device), []
        for peer in rows:
            since = peer.get("no_prefixes_since") or 0
            if not (7 * 86400 < now - since <= 8 * 86400 if over else peer.get("no_prefixes")):
                continue
            vrf, where, name, place = self._session_names(peer)
            # Its other address families may bring theirs as before, or lost another number
            others = any(other.get("prefixes_received") or other.get("no_prefixes") for other in rows
                         if other is not peer and self._session_names(other)[:2] == (vrf, where))
            family = str(peer.get("address_family") or "")
            found.append((vrf, where, family, name, ", ".join(filter(None, (place, family if others else ""))), peer.get("prefixes_before"), since))
        return sorted(found, key=lambda item: (-item[-1], item[:4]))

    def _silent_text(self, device, over=False):
        """Like "spine-02 (swp33s0), 103 before"."""
        silent = list(dict.fromkeys(f"{name} ({place}), {before} before" if place else f"{name}, {before} before"
                                    for _vrf, _where, _family, name, place, before, _since in self._silent_neighbors(device, over)))
        return "; ".join(silent[:5]) + (f"; and {len(silent) - 5} more" if len(silent) > 5 else "")

    def _not_up_yet_text(self, device):
        """". Not up yet: swp15", for a message that calls the others established."""
        names = list(dict.fromkeys(f"{name} ({place})" if place else name for _vrf, _where, name, place in
                                   (self._session_names(peer) for peer in self._sessions(device) if peer.get("not_up_yet"))))
        return f". Not up yet: {', '.join(names[:5])}" + (f" and {len(names) - 5} more" if len(names) > 5 else "") if names else ""

    def _without_bfd(self, device):
        """[(VRF, port or address, peer, where, hold time)] of the established sessions whose BFD is down, the newest first."""
        found = {}
        for peer in self._sessions(device):
            if peer.get("bfd_down"):
                vrf, where, name, place = self._session_names(peer)
                # One row per address family
                found.setdefault((vrf, where), (-(peer.get("bfd_since") or peer.get("bfd_look") or 0), vrf, where, name, place, peer.get("hold_time")))
        return [row[1:] for row in sorted(found.values(), key=lambda row: row[:3])]

    def _sessions_up(self, device):
        """How many neighbors an operator shut when all others are established, None when one is not.

        What else is a warning (a queue, no prefixes, no BFD) is no reason to keep an outage open.
        """
        rows = self._sessions(device)
        down = [peer for peer in rows if not str(peer.get("state", "")).lower().endswith("established") and not peer.get("not_up_yet")]
        if not rows or any(not peer.get("admin_down") for peer in down):
            return None
        return len({self._session_names(peer)[:2] for peer in down})

    @staticmethod
    def _minutes_down(neighbor):
        """The minutes since a neighbor of _lost_neighbors() went down, None when nobody knows."""
        try:
            return int(max(0, time.time() - float(neighbor[2])) // 60)
        except (OverflowError, TypeError, ValueError):
            return None

    def _newest_first(self, neighbor):
        minutes = self._minutes_down(neighbor)
        return math.inf if minutes is None else minutes

    def _bgp_neighbors_text(self, device, state):
        """Like "leaf-007 lost spine-03 (swp33s0), down for 12 minutes"."""
        lost = []
        for neighbor in sorted(self._lost_neighbors(device).values(), key=self._newest_first):
            name, where, *_ = neighbor
            text, minutes = f"{name} ({where})" if where else name, self._minutes_down(neighbor)
            if minutes is not None:
                count, unit = next((minutes // size, unit) for size, unit in
                                   ((1440, "day"), (60, "hour"), (1, "minute"))
                                   if minutes >= 2 * size or size == 1)
                text += f", down for {count} {unit}{'' if count == 1 else 's'}"
            lost.append(text + self._shut_there(device, name))
        silent, without = self._silent_text(device), self._without_bfd(device)
        names = [f"{name} ({place})" if place else name for _vrf, _where, name, place, _hold in without]
        bfd = "; ".join(names[:5]) + (f"; and {len(names) - 5} more" if len(names) > 5 else "")
        if lost:
            more = f"; and {len(lost) - 5} more" if len(lost) > 5 else ""
            return (f"{device} lost {'; '.join(lost[:5])}{more}" + (f". It gets no prefixes any more from {silent}" if silent else "")
                    + (f". BFD is down with {bfd}" if bfd else ""))
        if silent:
            return (f"{device} gets no prefixes any more from {silent}. The session is up: look at the route filters on both ends"
                    + (f". BFD is down with {bfd}" if bfd else ""))
        if bfd:
            holds = {hold for *_, hold in without if hold}
            one_end = all(self._no_bfd_there(device, name) for _vrf, _where, name, *_ in without)
            return (f"{device} has " + (f"no BFD with {bfd}: the other end does not have it configured" if one_end else f"lost BFD with {bfd}")
                    + ". The session is up, but a dead neighbor is noticed after the hold time" + (f" of {max(holds)} seconds" if holds else "") + " only"
                    + ("" if one_end else ": look at what drops the packets of BFD between the two"))
        others = []
        for peer in self._sessions(device):
            _vrf, _where, name, place = self._session_names(peer)
            issues, queued = peer.get("neighbor_issues") or [], max(peer.get("in_queue") or 0, peer.get("out_queue") or 0)
            what = ("administratively shut down" if peer.get("admin_down") else f"{queued} messages in its queue" if "high_queue" in issues else
                    f"only {peer.get('prefixes_received')} prefixes" if "low_prefixes" in issues else "")
            if what:
                others.append(f"{name} ({place}): {what}" if place else f"{name}: {what}")
        others = list(dict.fromkeys(others))
        if others and state != "CRITICAL":
            return f"Neighbors of {device} with a warning: " + "; ".join(others[:5]) + (f"; and {len(others) - 5} more" if len(others) > 5 else "")
        return "Processed BGP analysis reports that a neighbor " + (
            "exceeded the configured down-duration threshold" if state == "CRITICAL"
            else "is in a warning state (grace-period or queue/policy issue)")

    def _lost_by(self, devices):
        """Like "All of them lost spine-03. ", or how many lost which neighbor."""
        counts, newest = Counter(), {}
        for device in devices:
            lost = self._lost_neighbors(device).values()
            counts.update({neighbor[0] for neighbor in lost})
            for neighbor in lost:
                newest[neighbor[0]] = min(newest.get(neighbor[0], math.inf), self._newest_first(neighbor))
        shared = [(name, count) for name, count in
                  sorted(counts.items(), key=lambda item: (-item[1], newest[item[0]], item[0])) if count > 1]
        everyone = [name for name, count in shared[:3] if count == len(devices)]
        parts = [f"All of them lost {' and '.join(everyone)}"] if everyone else []
        parts += [f"{count} lost {name}" for name, count in shared[:3] if count < len(devices)]
        if len(shared) > 3:
            parts[-1] += f" (+{len(shared) - 3} more)"
        return ", ".join(parts) + ". " if parts else ""

    def _sessions_not_up(self, device, sessions):
        """The given sessions that are not established now, for a message."""
        device_bgp = (self._bgp_current_stats or {}).get(device) or {}
        shown = []
        for peer in device_bgp.get("neighbors") or []:
            if not isinstance(peer, dict):
                continue
            session = "%s/%s" % (peer.get("vrf") or "default",
                                 peer.get("interface") or peer.get("neighbor_name"))
            if (session in sessions
                    and not str(peer.get("state", "")).lower().endswith("established")):
                shown.append(session + (" (administratively shut down)"
                                        if peer.get("admin_down") else ""))
        return sorted(set(shown))

    def _bgp_flap_only_neighbors(self, device_bgp):
        """(critical, warning) counts of established neighbors whose grade
        comes from session flaps in the last hour alone."""
        thresholds = self.config.get('thresholds', {}).get('network', {}) \
            if isinstance(self.config, dict) else {}
        limits = bgp_thresholds.resolve(thresholds)
        critical = warning = 0
        neighbors = device_bgp.get("neighbors")
        for neighbor in neighbors if isinstance(neighbors, list) else ():
            if not isinstance(neighbor, dict):
                continue
            if not str(neighbor.get("state", "")).lower().endswith("established"):
                continue
            try:
                flaps = float(neighbor.get("flaps_1h") or 0)
            except (TypeError, ValueError):
                continue
            grade = bgp_thresholds.grade(limits, "bgp_flaps", flaps)
            if grade == "critical":
                critical += 1
            elif grade == "warning":
                warning += 1
        return critical, warning

    def get_device_bgp_flap_counts(self, device, window_seconds=3600, *, as_of=None):
        """Per-session BGP flap counts inside the window, or None.

        Events come from the flap_events index of the run-cached
        bgp_history.json parse; each event carries its own timestamp, so
        stale entries simply age out of the window.
        """
        current_stats, load_error = self._load_bgp_current_stats()
        if load_error is not None or current_stats is None:
            return None
        device_bgp = current_stats.get(device)
        if not isinstance(device_bgp, dict) or not device_bgp:
            return None
        if device_bgp.get("data_status", "current") in {"stale", "unknown"}:
            return None
        try:
            now = time.time()
            window = max(float(window_seconds), 0)
            cutoff = (now if as_of is None else as_of) - window
            counts = {}
            events = (self._bgp_flap_events or {}).get(device, [])
            if not isinstance(events, list):
                raise ValueError(f"invalid BGP flap events for {device}")
            for event in events:
                if not isinstance(event, dict):
                    raise ValueError(f"invalid BGP flap event for {device}")
                timestamp = float(event.get("ts") or 0)
                flap_count = int(event.get("count") or 0)
                if not math.isfinite(timestamp) or timestamp > now + 300:
                    raise ValueError(f"invalid BGP flap timestamp for {device}")
                if as_of is not None and timestamp > as_of:
                    continue
                if window <= 3600 and "gap_start" in event:
                    continue
                if timestamp >= cutoff and flap_count > 0:
                    session = "%s/%s" % (
                        event.get("vrf") or "default",
                        event.get("neighbor") or "?",
                    )
                    counts[session] = counts.get(session, 0) + flap_count
            if (not counts and device_bgp.get("flaps_compared") is False
                    and not device_bgp.get("inventory_confirmed")
                    and not device_bgp.get("compared_sessions", {}).get("flaps")):
                return None
            return counts
        except (ValueError, TypeError) as exc:
            print(f"    ❌ Could not evaluate BGP flaps for {device}: {exc}")
            self.had_error = True
            return None

    def get_device_bgp_update_storms(self, device, window_seconds=3600, *, as_of=None):
        """Per-session peak update rate above the session's quiet rate
        (msgs/min) inside the window, or None.

        Storm entries come from the update_storms index of the run-cached
        bgp_history.json parse; no additional file reads.
        """
        current_stats, load_error = self._load_bgp_current_stats()
        if load_error is not None or current_stats is None:
            return None
        device_bgp = current_stats.get(device)
        if not isinstance(device_bgp, dict) or not device_bgp:
            return None
        if device_bgp.get("data_status", "current") in {"stale", "unknown"}:
            return None
        try:
            now = time.time()
            window = max(float(window_seconds), 0)
            cutoff = (now if as_of is None else as_of) - window
            rates = {}
            events = (self._bgp_update_storms or {}).get(device, [])
            if not isinstance(events, list):
                raise ValueError(f"invalid BGP update storms for {device}")
            for event in events:
                if not isinstance(event, dict):
                    raise ValueError(f"invalid BGP update storm for {device}")
                timestamp = float(event.get("ts") or 0)
                # The thresholds apply to the rate above the session's quiet
                # (keepalive) rate, as on the BGP page. Events recorded before
                # that was tracked carry the total rate only; 20 msgs/min of
                # keepalives are assumed for them, like the analyzer does.
                if event.get("above_quiet") is not None:
                    rate = float(event.get("above_quiet") or 0)
                else:
                    rate = float(event.get("rate") or 0) - 20.0
                if not math.isfinite(timestamp) or timestamp > now + 300:
                    raise ValueError(
                        f"invalid BGP update storm timestamp for {device}")
                if as_of is not None and timestamp > as_of:
                    continue
                if timestamp >= cutoff and rate > 0:
                    session = "%s/%s" % (
                        event.get("vrf") or "default",
                        event.get("neighbor") or "?",
                    )
                    rates[session] = max(rates.get(session, 0.0), rate)
            if (not rates and device_bgp.get("storms_compared") is False
                    and not device_bgp.get("inventory_confirmed")
                    and not device_bgp.get("compared_sessions", {}).get("storms")):
                return None
            return rates
        except (ValueError, TypeError) as exc:
            print(f"    ❌ Could not evaluate BGP update storms for {device}: {exc}")
            self.had_error = True
            return None

    def _load_system_watchdog(self):
        """Run-cached parse of system-watchdog-state.json (may be absent)."""
        if self._watchdog_loaded:
            return self._watchdog_hosts, self._watchdog_error
        self._watchdog_loaded = True
        state_file = self.monitor_results / "system-watchdog-state.json"
        if not state_file.exists():
            # Pre-upgrade installation: the watchdog never ran. Not an error.
            return None, None
        try:
            with open(state_file, 'r') as f:
                payload = json.load(f)
            hosts = payload.get("hosts") if isinstance(payload, dict) else None
            if not isinstance(hosts, dict):
                raise ValueError("watchdog state hosts must be an object")
            self._watchdog_hosts = hosts
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            self._watchdog_error = exc
        return self._watchdog_hosts, self._watchdog_error

    def get_device_watchdog_events(self, device, kind=None, since=None):
        """Return only current events. Missing evidence for this sensor is unknown.

        ``since`` adds the events of the samples taken after that time.
        """
        hosts, load_error = self._load_system_watchdog()
        if load_error is not None:
            print(f"    ❌ Error reading watchdog state for {device}: {load_error}")
            self.had_error = True
            return None
        if hosts is None:
            return None
        host_state = hosts.get(device)
        if not isinstance(host_state, dict):
            return None
        try:
            # Old snapshots stamped both domains with a single wall_ts.
            sample_ts = float(host_state.get("sample_ts", host_state.get("wall_ts")) or 0)
            now = time.time()
            if not math.isfinite(sample_ts) or not 0 < sample_ts <= now + 300:
                return None
            if kind and "sample_ts" in host_state:
                stamp = "services_ts" if kind == "service-restart" else "wall_ts"
                if host_state.get(stamp) != sample_ts:
                    return None
            max_age = self.get_data_max_age_seconds()
            if now - sample_ts > max_age:
                # Stale collection: assert nothing, like the other domains.
                return None
            events = host_state.get("events") or []
            if not isinstance(events, list):
                raise ValueError(f"invalid watchdog events for {device}")
            fresh = []
            for event in events:
                if not isinstance(event, dict):
                    raise ValueError(f"invalid watchdog event for {device}")
                timestamp = float(event.get("ts") or 0)
                if not math.isfinite(timestamp) or timestamp > now + 300:
                    raise ValueError(
                        f"invalid watchdog timestamp for {device}")
                missed = (isinstance(since, (int, float)) and since < timestamp < sample_ts
                          and now - timestamp <= max_age)
                if (timestamp == sample_ts or missed) and (
                        not kind or event.get("kind") == kind):
                    fresh.append(event)
            return fresh
        except (ValueError, TypeError) as exc:
            print(f"    ❌ Could not evaluate watchdog events for {device}: {exc}")
            self.had_error = True
            return None

    def get_device_asset_status(self, device):
        """Get asset status for a device"""
        try:
            # Check if device exists in monitoring results (simple check)
            device_file = self.monitor_results / f"{device}.html"
            if device_file.exists():
                return "successful"
            else:
                return "failed"
        except:
            return "failed"

    def get_device_ber_status(self, device):
        """Get BER status for a device"""
        self.__dict__.setdefault("_ber_scope", {}).pop(device, None)
        self.__dict__.setdefault("_ber_faults", {}).pop(device, None)
        self.__dict__.setdefault("_ber_retired", set()).discard(device)
        try:
            # Per-device shard first (ber-history/<host>.json); the legacy
            # monolith stays readable until its one-time migration runs.
            shard_file = self.monitor_results / "ber-history" / f"{device}.json"
            history_file = self.monitor_results / "ber_history.json"
            if shard_file.exists():
                payload = json.loads(shard_file.read_text(encoding="utf-8"))
                current = payload.get("current", {})
            elif (self.monitor_results / "ber-history").is_dir():
                # Shard era, but this device produced no current BER data.
                return "not_applicable"
            elif history_file.exists():
                payload = json.loads(history_file.read_text(encoding="utf-8"))
                current = payload.get("current_ber_stats", {})
            else:
                return "unknown"
            if not isinstance(current, dict):
                raise ValueError("current BER stats must be an object")
            grades = []
            evaluated = set()
            faults = {}
            idle_ports = 0
            symbol_ports = 0
            awaiting = 0
            max_age_seconds = self.get_data_max_age_seconds()
            now = time.time()
            for port_name, port_stats in current.items():
                if (not isinstance(port_name, str) or
                        port_name.split(":", 1)[0] != device or
                        not isinstance(port_stats, dict)):
                    continue
                # Defense in depth: a "current" record whose own timestamp
                # predates the freshness window is a leftover, not live
                # evidence, and must not grade the device.
                record_time = port_stats.get("timestamp")
                if (not isinstance(record_time, bool) and
                        isinstance(record_time, (int, float)) and
                        math.isfinite(float(record_time)) and
                        now - float(record_time) > max_age_seconds):
                    continue
                # An idle port (no traffic and no errors: unused or down)
                # is complete evidence of nothing to grade, not a missing
                # sample, and must not turn the device unknown. That holds
                # for a port that had a PHY fault when its link went down:
                # a down link never gets the reading that would clear it.
                if port_stats.get("sample_status") == "idle":
                    idle_ports += 1
                    evaluated.add(port_name)
                    continue
                # The effective grade includes live PHY evidence and error
                # deltas even below the packet threshold for frame density.
                grade = str(
                    port_stats.get("effective_grade")
                    or port_stats.get("status")
                    or port_stats.get("grade")
                    or "unknown"
                ).lower()
                if (port_stats.get("sample_status") in (
                        "insufficient_traffic", "baseline", "counter_reset")
                        and grade not in ("warning", "warnings", "critical")):
                    awaiting += 1
                    continue
                if grade == "warning" and port_stats.get("symbols_only"):
                    # A few symbol errors stay on the page and send no message
                    symbol_ports += 1
                    grade = "good"
                grades.append(grade)
                if grade in ("warning", "warnings", "critical"):
                    faults[port_name] = grade
                    evaluated.add(port_name)
                elif grade in ("excellent", "good", "ok"):
                    evaluated.add(port_name)
            # Remembered for the alert step, which words a recovery
            # differently while idle ports are left ungraded.
            self.__dict__.setdefault("_ber_idle_ports", {})[device] = idle_ports
            self.__dict__.setdefault("_ber_symbol_ports", {})[device] = symbol_ports
            previous = {}
            if self._state_severity_rank(self.get_alert_state(device, "ber_health")):
                marker = self._alert_marker_file(device, "ber_health", "ports")
                try:
                    previous = json.loads(marker.read_text())
                    if not isinstance(previous, dict):
                        raise ValueError("invalid BER incident ports")
                except FileNotFoundError:
                    # Before per-port tracking an open incident had no scope.
                    if awaiting and not faults:
                        return "not_applicable"
            unresolved = {port: grade for port, grade in previous.items()
                          if port not in evaluated}
            if unresolved and evaluated and payload.get("interfaces_complete") is True:
                # The same complete /proc/net/dev inventory that retires
                # baselines confirms split/renamed ports. An incomplete
                # capture or a still-listed, ungraded port cannot do so.
                for port in unresolved.keys() - current.keys():
                    self._ber_retired.add(device)
                    del unresolved[port]
            scope = {**unresolved, **faults}
            self.__dict__.setdefault("_ber_faults", {})[device] = [
                {port.partition(":")[2]: grade for port, grade in graded.items()} for graded in (scope, previous)]
            if scope != previous:
                self._ber_scope[device] = scope
            # A sibling cannot clear or downgrade an unmeasured port. New
            # critical evidence still raises an alert during a partial poll.
            if unresolved and (not faults or (
                    "critical" in unresolved.values() and "critical" not in faults.values())):
                return "not_applicable"
            if not grades:
                return "ok" if idle_ports or awaiting else "not_applicable"
            priority = {
                "critical": 4, "warning": 3, "warnings": 3,
                "unknown": 2, "good": 1, "excellent": 0,
            }
            result = max(grades, key=lambda value: priority.get(value, 2))
            return "warnings" if result == "warning" else result
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(f"    ❌ Error reading BER status for {device}: {exc}")
            self.had_error = True
            return "unknown"

    def get_device_flap_status(self, device):
        """Get link flap status for a device from processed summary"""
        counts = self.get_device_flap_counts(device, window_seconds=3600, precise_rate=True)
        if counts is None:
            return "unknown"
        thresholds = self.config.get('thresholds', {}).get('network', {})
        try:
            warning, critical = bgp_thresholds.link_flap_limits(thresholds)
        except (OverflowError, TypeError, ValueError):
            warning, critical = 10, 20
        if critical > 0 and any(count >= critical for count in counts.values()):
            return "critical"
        if warning > 0 and any(count >= warning for count in counts.values()):
            return "warnings"
        if self.get_device_flap_day_warnings(device):
            return "warnings"
        if not self._flap_device_coverage_current(device):
            return "unknown"
        return "stable"
    
    def get_device_optical_status(self, device):
        """Get optical diagnostics status for a device from processed summary"""
        try:
            # Per-device shard first (optical-history/<host>.json); the
            # legacy monolith stays readable until its one-time migration.
            shard_file = (
                self.monitor_results / "optical-history" / f"{device}.json"
            )
            optical_history_file = self.monitor_results / "optical_history.json"
            if shard_file.exists():
                optical_data = json.loads(
                    shard_file.read_text(encoding="utf-8")
                )
                current_stats = optical_data.get("current", {})
            elif (self.monitor_results / "optical-history").is_dir():
                # Shard era, but this device has no optical ports on record.
                return "not_applicable"
            elif optical_history_file.exists():
                with open(optical_history_file, 'r') as f:
                    optical_data = json.load(f)
                current_stats = optical_data.get("current_optical_stats", {})
            else:
                return "unknown"
            if not isinstance(current_stats, dict):
                raise ValueError("current_optical_stats must be an object")
            port_health = {}
            unused = self.__dict__.setdefault("_optical_unused", {})[device] = []
            for port_name, stats in current_stats.items():
                if (not isinstance(port_name, str) or
                        port_name.split(":", 1)[0] != device or
                        not isinstance(stats, dict)):
                    continue
                health = str(stats.get("health_status", "unknown")).lower()
                # Shut on the switch, or never connected: there is nothing to tell of it
                port_health[port_name.partition(":")[2]] = "good" if health == "unused" else health
                if health == "unused":
                    unused.append(port_name.partition(":")[2])
            retired = optical_data.get("optics_retired_at")
            self.__dict__.setdefault("_optical_retirements", {})[device] = (
                retired if isinstance(retired, (float, int)) and math.isfinite(retired) else None
            )
            # A cage that has been empty for more than a week is told no longer, and nothing has recovered
            self.__dict__.setdefault("_optical_missing", {})[device] = {
                port for port, entry in (optical_data.get("port_memory") or {}).items()
                if isinstance(entry, dict) and entry.get("pulled") and not entry.get("moved") and port not in current_stats}
            pending = set(optical_data.get("pending_metrics", {}))
            conditions = optical_data.get("pending_conditions")
            if isinstance(conditions, list):
                pending.update(p for p in conditions if isinstance(p, str) and p not in current_stats)
            self.__dict__.setdefault("_optical_pending", {})[device] = {
                port.partition(":")[2] for port in pending if port.startswith(device + ":")
            }
            # Of these, the ports whose own degradation awaits a reading.
            self.__dict__.setdefault("_optical_pending_faults", {})[device] = {
                port.partition(":")[2] for port in optical_data.get("pending_metrics", {})
            }
            health_values = list(port_health.values())
            if not health_values:
                if (optical_data.get("optics_retired") is True
                        and not current_stats and not optical_data.get("history")
                        and not optical_data.get("pending_metrics")):
                    return "retired"
                return "not_applicable"
            # Remembered for the alert step, which has to tell a degradation
            # that cleared from a degrading port that went down, unreadable
            # or unplugged itself.
            self.__dict__.setdefault("_optical_port_health", {})[device] = (
                port_health
            )
            priority = {
                "critical": 7, "down": 6, "warning": 5,
                "unknown": 4, "unplugged": 3, "good": 2,
                "excellent": 1,
            }
            result = max(
                health_values, key=lambda value: priority.get(value, 3)
            )
            if result in ("down", "warning") and "warning" in health_values:
                # A link-down, unreadable or unplugged port must neither
                # hide a degrading one nor replace its recovery; only
                # CRITICAL outranks the pair.
                beside = self._optical_base_condition(health_values)
                return f"warnings+{beside}" if beside else "warnings"
            return result
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(f"    ❌ Error reading optical status for {device}: {exc}")
            self.had_error = True
            return "unknown"

    def get_stats_from_html(self, html_filename):
        """Extract statistics from HTML analysis files using specific element IDs"""
        try:
            html_file = self.monitor_results / html_filename
            if not html_file.exists():
                return {}
                
            with open(html_file, 'r', encoding='utf-8') as f:
                content = f.read()

            collection_status = (
                self.extract_attribute_value(
                    content, "data-collection-status"
                ) or self.extract_attribute_value(
                    content, "data-coverage-status"
                ) or "current"
            ).lower()
            if collection_status == "unavailable":
                print(
                    f"    ❌ {html_filename} has no current device telemetry"
                )
                self.had_error = True
                return {}

            expected = self.extract_attribute_int(
                content, "data-coverage-expected"
            )
            if expected is None:
                expected = self.extract_attribute_int(
                    content, "data-expected-devices"
                )
            current = self.extract_attribute_int(
                content, "data-coverage-current"
            )
            if current is None:
                current = self.extract_attribute_int(
                    content, "data-current-devices"
                )
            coverage_partial = (
                self.extract_attribute_value(
                    content, "data-coverage-partial"
                ) or ""
            ).lower() == "true"
            if collection_status == "partial":
                coverage_partial = True
            if expected is not None and current is not None and current < expected:
                coverage_partial = True

            # Extract numbers from stable element IDs and hidden metadata.  The
            # metadata does not change the report layout; it prevents an
            # unreachable or partially collected domain being read as healthy.
            stats = {}
            required_metrics = []
            
            if "hardware" in html_filename:
                excellent = self.extract_element_value(content, 'excellent-devices')
                good = self.extract_element_value(content, 'good-devices')
                warnings = self.extract_element_value(content, 'warning-devices')
                critical = self.extract_element_value(content, 'critical-devices')
                unknown = self.extract_attribute_int(
                    content, 'data-unknown-devices'
                )
                if unknown is None:
                    unknown = 0
                
                stats = {
                    "excellent": excellent,
                    "good": good,
                    "warnings": warnings,
                    "critical": critical,
                    "unknown": unknown,
                }
                required_metrics = ["excellent", "good", "warnings", "critical"]
                
            elif "optical" in html_filename:
                excellent = self.extract_element_value(content, 'excellent-ports')
                good = self.extract_element_value(content, 'good-ports')
                warnings = self.extract_element_value(content, 'warning-ports')
                critical = self.extract_element_value(content, 'critical-ports')
                down = self.extract_element_value(content, 'down-ports')
                if down is None:
                    # Backward compatibility with reports generated before
                    # DOWN received its own summary card.
                    down = 0
                total = self.extract_element_value(content, 'total-ports')
                unplugged = self.extract_attribute_int(
                    content, 'data-optical-unplugged'
                )
                unknown = self.extract_attribute_int(
                    content, 'data-optical-unknown'
                )
                # One pre-upgrade report may lack the machine metadata. Its
                # table rows still carry the exact category and avoid folding
                # unplugged cages into UNKNOWN diagnostics.
                if unplugged is None:
                    unplugged = len(re.findall(
                        r'<tr\b[^>]*\bdata-health=["\']unplugged["\']',
                        content, re.IGNORECASE,
                    ))
                if unknown is None:
                    unknown = len(re.findall(
                        r'<tr\b[^>]*\bdata-health=["\']unknown["\']',
                        content, re.IGNORECASE,
                    ))
                known = [excellent, good, warnings, critical, down, unplugged, unknown,
                         self.extract_attribute_int(content, 'data-optical-unused') or 0]
                if (total is not None and all(value is not None for value in known)
                        and sum(known) != total):
                    unknown = None
                if unknown and unknown > 0:
                    coverage_partial = True
                
                stats = {
                    "excellent": excellent,
                    "good": good,
                    "warnings": warnings,
                    "critical": critical,
                    "down": down,
                    "unplugged": unplugged,
                    "unknown": unknown,
                }
                required_metrics = [
                    "excellent", "good", "warnings", "critical",
                    "unplugged", "unknown"
                ]
                
            elif "ber" in html_filename:
                excellent = self.extract_element_value(content, 'excellent-ports')
                good = self.extract_element_value(content, 'good-ports')
                warnings = self.extract_element_value(content, 'warning-ports')
                critical = self.extract_element_value(content, 'critical-ports')
                unknown = self.extract_element_value(content, 'unknown-ports')
                # Subset of the ungraded ports that are idle (unused or
                # down). Reports generated before the split carry no
                # attribute; all their ungraded ports count as awaiting.
                idle = self.extract_attribute_int(content, 'data-ber-idle')
                
                stats = {
                    "excellent": excellent,
                    "good": good,
                    "warnings": warnings,
                    "critical": critical,
                    "unknown": unknown,
                    "idle": idle or 0,
                    # Of the warnings those for a few symbol errors alone
                    "symbols_only": self.extract_attribute_int(content, 'data-ber-symbols-only') or 0,
                }
                required_metrics = [
                    "excellent", "good", "warnings", "critical", "unknown"
                ]
                
            elif "link-flap" in html_filename:
                stable = self.extract_element_value(content, 'stable-ports')
                problematic = self.extract_element_value(content, 'problematic-ports')
                warnings = self.extract_attribute_int(
                    content, 'data-warning-ports'
                )
                critical = self.extract_attribute_int(
                    content, 'data-critical-ports'
                )
                if warnings is None and critical is None:
                    # Legacy reports had a single problematic bucket.
                    warnings, critical = 0, problematic
                
                stats = {
                    "stable": stable,
                    "warnings": warnings,
                    "critical": critical,
                }
                required_metrics = ["stable", "warnings", "critical"]
                
            elif "bgp" in html_filename:
                established = self.extract_element_value(content, 'established-neighbors')
                # The "Down/Problem" card counts warning and critical
                # neighbors, most of them established sessions that flapped;
                # the summary printed it as "Down". The page states the
                # sessions that are not established separately.
                down = self.extract_attribute_int(content, 'data-down-neighbors')
                if down is None:
                    down = self.extract_element_value(content, 'down-neighbors')
                stale = self.extract_element_value(content, 'stale-devices')
                unknown = self.extract_element_value(content, 'unknown-devices')
                warnings = self.extract_attribute_int(
                    content, 'data-warning-neighbors'
                )
                critical = self.extract_attribute_int(
                    content, 'data-critical-neighbors'
                )
                if warnings is None and critical is None:
                    warnings, critical = 0, down
                bgp_current = self.extract_attribute_int(
                    content, 'data-current-bgp-devices'
                )
                evpn_current = self.extract_attribute_int(
                    content, 'data-current-evpn-devices'
                )
                if expected is not None:
                    available_counts = [
                        value for value in (bgp_current, evpn_current)
                        if value is not None
                    ]
                    if available_counts:
                        current = min(available_counts)
                        coverage_partial = coverage_partial or current < expected
                
                stats = {
                    "established": established,
                    "unresolved": self.extract_attribute_int(content, "data-unresolved-neighbors") or 0,
                    "down": down,
                    "warnings": warnings,
                    "critical": critical,
                    "stale": stale,
                    "unknown": unknown,
                }
                required_metrics = [
                    "established", "down", "warnings", "critical",
                    "stale", "unknown",
                ]

            missing_metrics = [
                name for name in required_metrics if stats.get(name) is None
            ]
            if not stats or missing_metrics:
                if missing_metrics:
                    print(
                        f"    ❌ Missing metrics in {html_filename}: "
                        f"{', '.join(missing_metrics)}"
                    )
                self.had_error = True
                return {}
            stats.update({
                "collection_status": collection_status,
                "coverage_partial": coverage_partial,
                "coverage_expected": expected,
                "coverage_current": current,
            })
            return stats
            
        except Exception as e:
            print(f"    ❌ Error reading stats from {html_filename}: {e}")
            self.had_error = True
            return {}

    def get_duplicate_stats(self):
        """Read the duplicate report's authoritative machine summary."""
        report = self.monitor_results / "duplicate-analysis.html"
        if not report.is_file():
            print(f"    ❌ Duplicate report is missing: {report}")
            self.had_error = True
            return {}
        try:
            content = report.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            print(f"    ❌ Could not read duplicate report: {exc}")
            self.had_error = True
            return {}

        collection_status = (
            self.extract_attribute_value(content, "data-collection-status")
            or ""
        ).lower()
        active = self.extract_attribute_int(
            content, "data-confirmed-ip-active"
        )
        signature = self.extract_attribute_value(content, "data-active-ip-signature") or ""
        quiesced = self.extract_attribute_int(content, "data-ip-quiesced")
        expected = self.extract_attribute_int(content, "data-coverage-expected")
        current = self.extract_attribute_int(content, "data-coverage-current")
        failures = self.extract_attribute_int(content, "data-coverage-failures")
        partial_text = (
            self.extract_attribute_value(content, "data-coverage-partial")
            or ""
        ).lower()

        required = (active, quiesced, expected, current, failures)
        if collection_status not in {"current", "partial"} or any(
                value is None for value in required):
            print("    ❌ Duplicate report has no valid current machine summary")
            self.had_error = True
            return {}
        if partial_text not in {"true", "false"}:
            print("    ❌ Duplicate report has invalid coverage metadata")
            self.had_error = True
            return {}

        coverage_partial = (
            collection_status == "partial"
            or partial_text == "true"
            or failures > 0
            or current < expected
        )
        names = (self._load_domain_summary("duplicate-summary.json") or {}).get("active_ips") or []
        return {
            "active": active,
            # Like "10.1.0.5 in VLAN 102"; none of hundreds, or of an older analyzer
            "active_ips": names if len(names) == active else [],
            "active_ip_signature": signature if active and re.fullmatch(r"[a-f0-9]{64}", signature) else "",
            "quiesced": quiesced,
            "coverage_expected": expected,
            "coverage_current": current,
            "coverage_failures": failures,
            "coverage_partial": coverage_partial,
            "collection_status": collection_status,
        }

    def extract_attribute_value(self, html_content, attribute):
        """Return one quoted machine-readable HTML attribute value."""
        try:
            pattern = rf'\b{re.escape(attribute)}="([^"]*)"'
            match = re.search(pattern, html_content, re.IGNORECASE)
            return match.group(1) if match else None
        except (TypeError, re.error):
            return None

    def extract_attribute_int(self, html_content, attribute):
        """Return a non-negative integer HTML attribute, or None."""
        value = self.extract_attribute_value(html_content, attribute)
        if value is None or not re.fullmatch(r'\d+', value.strip()):
            return None
        return int(value)

    def extract_element_value(self, html_content, element_id):
        """Extract numeric value from HTML element by ID"""
        try:
            # Look for id="element_id">number
            pattern = rf'id="{re.escape(element_id)}"[^>]*>\s*(\d+)'
            match = re.search(pattern, html_content)
            if match:
                return int(match.group(1))
            return None
        except (TypeError, ValueError, re.error):
            return None

    def get_log_stats_from_json(self):
        """Get log statistics from log_summary.json (JavaScript logic)"""
        try:
            log_summary_file = self.monitor_results / "log_summary.json"
            if not log_summary_file.exists():
                return {}
                
            with open(log_summary_file, 'r') as f:
                log_data = json.load(f)

            if log_data.get("collection_status") != "current":
                print("    ❌ log_summary.json has no current device telemetry")
                self.had_error = True
                return {}
            
            totals = log_data.get("totals")
            required = ("critical", "warning", "error", "info")
            if not isinstance(totals, dict) or any(
                    key not in totals
                    or isinstance(totals[key], bool)
                    or not isinstance(totals[key], (int, float))
                    or totals[key] < 0
                    for key in required):
                print("    ❌ log_summary.json has incomplete totals")
                self.had_error = True
                return {}
            coverage = log_data.get("coverage", {})
            if coverage is None:
                coverage = {}
            if not isinstance(coverage, dict):
                print("    ❌ log_summary.json has invalid coverage metadata")
                self.had_error = True
                return {}
            expected_devices = coverage.get("expected_devices", [])
            current_devices = coverage.get("current_devices", [])
            if (not isinstance(expected_devices, list) or
                    not isinstance(current_devices, list)):
                print("    ❌ log_summary.json has invalid coverage device lists")
                self.had_error = True
                return {}
            return {
                "critical": totals["critical"],
                "warnings": totals["warning"],
                "errors": totals["error"],
                "info": totals["info"],
                **{f"everyday_{severity}s": sum(counts.get(severity, 0) for counts in (log_data.get("everyday") or {}).values()) for severity in ("warning", "error")},
                "collection_status": "current",
                "coverage_partial": bool(coverage.get("partial", False)),
                "coverage_expected": len(expected_devices),
                "coverage_current": len(current_devices),
            }
            
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as e:
            print(f"    ❌ Error reading log stats from JSON: {e}")
            self.had_error = True
            return {}

    def _unread_for_the_first_time(self, created_time, issues):
        """The rows without information whose ports were in order in the LLDP report before this one."""
        path = self._alert_marker_file("_fabric", "lldp_topology", "ports")
        ports = {"/".join(row[:2]): row for row in issues}
        try:
            last, now, before = json.loads(path.read_text())
        except (OSError, ValueError, TypeError):
            last, now, before = None, None, None
        if last != created_time:
            before = now
            self._atomic_write_state(path, json.dumps([created_time, ports, before]))
        if not isinstance(before, dict):
            return set(), {}
        unread = [row for row in issues if row[2] == "No-Info" and row[1].strip().lower() not in {"", "none", "n/a"}]
        # The cables of a switch that is told as unreachable stand in the same message: they were a second one half an hour later
        dead = {name for name, status in (self.get_asset_stats(self.get_inventory_devices()) or {}).get("statuses", {}).items() if status == "unreachable"}
        return {row for row in unread if "/".join(row[:2]) not in before and row[0] not in dead}, {
            row: tuple(before["/".join(row[:2])]) for row in unread if before.get("/".join(row[:2]), row)[2] != "No-Info"}

    def get_lldp_stats_from_ini(self):
        """Get strict Wiring-compatible statistics from lldp_results.ini."""
        try:
            # Check for lldp_results.ini in different locations
            canonical_lldp = self.script_dir / "lldp-results" / "lldp_results.ini"
            if (isinstance(self.run_manifest, dict) and
                    self.run_manifest.get("pipeline_complete")):
                # Parse the immutable copy bundled with this monitor run.
                possible_paths = [
                    self.monitor_results / ".pipeline-inputs" / "lldp_results.ini"
                ]
            else:
                possible_paths = [
                    canonical_lldp,
                    self.script_dir.parent / "html" / "lldp_results.ini",
                    self.monitor_results / "lldp_results.ini",
                ]
            
            existing_paths = [path for path in possible_paths if path.is_file()]
            lldp_file = max(
                existing_paths, key=lambda path: path.stat().st_mtime,
                default=None,
            )
                    
            if not lldp_file:
                print(f"    ❌ No lldp_results.ini found in any expected location")
                return {}
            if not self.source_matches_run_manifest("lldp", lldp_file):
                return {}
                
            report = parse_lldp_report(
                lldp_file.read_text(encoding="utf-8")
            )
            # Naive legacy timestamps deliberately retain the historical local
            # timezone interpretation.  ISO headers carry their explicit offset.
            file_mtime = lldp_file.stat().st_mtime
            tolerance = asset_timestamp_tolerance_seconds()
            if report.timestamp_is_timezone_aware:
                created_time = report.created_at.timestamp()
                if abs(file_mtime - created_time) > tolerance:
                    created_time = None
            else:
                # Shared fold-aware parser: naive Created times are ambiguous
                # during the DST fall-back hour (same contract as assets.ini).
                created_time = parse_created_timestamp(
                    report.created_at.strftime("%Y-%m-%d %H-%M-%S"),
                    file_mtime,
                    tolerance,
                )
            if created_time is None:
                print("    ❌ lldp_results.ini Created time does not match file mtime")
                return {}
            lldp_age = time.time() - created_time
            max_age = self.get_data_max_age_seconds()
            if lldp_age < -300 or lldp_age > max_age:
                print("    ❌ lldp_results.ini is stale or from the future")
                return {}
            
            stats = report.counts.as_dict(include_total=True)
            # What nobody has plugged yet, and a server of the plan that is there and does not speak LLDP, are no fault
            never, mute = self._plan_links(report.created_at.timestamp())
            waiting = {(r.local_device, r.local_port) for r in report.rows
                       if r.status == "Fail" and r.port_status == "DOWN" and (r.local_device, r.local_port) in never}
            silent = {(r.local_device, r.local_port) for r in report.rows
                      if r.status == "No-Info" and (r.local_device, r.local_port) in mute}
            stats["never_connected"], stats["without_lldp"] = len(waiting), len(silent)
            stats["failed"] -= len(waiting)
            stats["no_info"] -= len(silent)
            # A different endpoint can fail while the totals stay fixed.
            # The full set drives the alert, independent of file order.
            issues = sorted(
                (r.local_device, r.local_port, r.status, r.expected_device,
                 r.expected_port, r.actual_device, r.actual_port, r.port_status)
                for r in report.rows if (r.status != "Pass"
                or r.local_port.strip().lower() in {"", "none", "n/a"})
                and (r.local_device, r.local_port) not in waiting | silent)
            # A switch that one scan did not read is no news about its cables: two do
            waiting, was = self._unread_for_the_first_time(created_time, issues)
            two = {f"{r.local_device}/{r.local_port}" for r in report.rows if r.ambiguity}
            stats["no_info"] -= len(waiting) + len(was)
            stats["no_info_once"] = len(waiting)
            for row in was.values():
                stats["failed" if row[7] == "DOWN" else "warnings"] += 1
            issues = sorted(was.get(row, row) for row in issues if row not in waiting)
            if issues:
                stats["issue_signature"] = hashlib.sha256(
                    json.dumps(issues).encode()).hexdigest()
                # By its port, whatever stands at the other end: 2 for one that is down. In the
                # wrong port is another fault than down, which somebody may know of already
                down = lambda port, state: state == "DOWN" or port.strip().lower() in {"", "none", "n/a"}
                stats["issue_grades"] = {f"{host}/{port}" + (
                                             "" if status != "Fail" or down(port, state) else " (two neighbors)" if f"{host}/{port}" in two else " (wrong neighbor)"):
                                         2 if status != "No-Info" and down(port, state) else 1
                                         for host, port, status, *_, state in issues}
                stats["issue_reasons"] = self._shut_ports()
                stats["issue_ports"] = ", ".join(
                    f"{host}/{port}" + stats["issue_reasons"].get(f"{host}/{port}", "") for host, port, *_ in issues[:3])
                if len(issues) > 3:
                    stats["issue_ports"] += f" (+{len(issues) - 3} more)"
            return stats
            
        except LLDPReportError as e:
            print(f"    ❌ Invalid lldp_results.ini schema: {e}")
            return {}
        except Exception as e:
            print(f"    ❌ Error reading LLDP stats from INI: {e}")
            return {}

    def _plan_links(self, created):
        """({(switch, port)} that never had a link, {(switch, port)} of a server without LLDP), as problem_events.py found them in the
        cable report of that time; nothing of another report."""
        try:
            found = json.loads((self.monitor_results / "plan-links.json").read_text(encoding="utf-8"))
            if abs(found["created"] - created) > 1:
                return set(), set()
            return tuple({(host, port) for host, ports in found[kind].items() for port in ports} for kind in ("never_connected", "without_lldp"))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return set(), set()

    def _shut_ports(self):
        """{"leaf-01/swp1": " (shut by the switch: BPDU guard)"}, the ports that their switch held down itself in the last LLDP
        check, or that somebody has shut on it."""
        try:
            with open(self.script_dir / "lldp-results" / "lldp_neighbors.json", encoding="utf-8") as handle:
                return {f"{host}/{port}": f" (shut by the switch: {entry['shut_by']})" if entry.get("shut_by") else " (administratively down)"
                        for host, ports in json.load(handle)["ports"].items()
                        for port, entry in ports.items() if entry.get("shut_by") or entry.get("admin_down")}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def is_summary_time(self):
        """Check if it's time for scheduled summary"""
        return self.due_summary_slot() is not None

    def due_summary_slot(self):
        """Return the newest daily summary slot already reached today, or None.

        check_alerts runs at the end of the monitoring pipeline, minutes
        after the cron minute, so an exact HH:MM match would never fire.
        Comparing the reached slot against the last-sent slot marker lets a
        scheduled summary fire exactly once per configured time per day.
        Setting frequency.daily_summary to false suppresses scheduled daily
        slots while keeping state-change summaries active.
        """
        freq = self.config.get('frequency', {})
        if freq.get('daily_summary', True) is False:
            return None
        strategy = self.config.get('alert_strategy', {})
        summary_times = strategy.get('summary_times')
        if not summary_times:
            summary_times = ['09:00']

        # Written by hand: one time without a list, 9:00, the hour alone, or
        # 17:00 without quotation marks, which YAML reads as 1020, a number of base 60.
        times = [
            "%02d:%02d" % divmod(slot, 60) if type(slot) is int and slot > 59
            else re.sub(r"^\d\d?$", r"\g<0>:00", str(slot).strip()).zfill(5)
            for slot in (summary_times if isinstance(summary_times, list) else [summary_times])
        ]
        now = datetime.datetime.now()
        current_time = now.strftime("%H:%M")
        due_times = [
            slot for slot in times
            if re.fullmatch(r'\d{2}:\d{2}', slot) and slot <= current_time
        ]
        if not due_times:
            return None
        return f"{now.strftime('%Y-%m-%d')} {max(due_times)}"

    def due_weekly_slot(self):
        """Return the ISO week token when frequency.weekly_report is due (Mon >= 09:00)."""
        freq = self.config.get('frequency', {})
        if not freq.get('weekly_report', False):
            return None
        now = datetime.datetime.now()
        if now.weekday() != 0 or now.strftime("%H:%M") < "09:00":
            return None
        iso_year, iso_week, _ = now.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"

    def check_changes_only(self, devices):
        """Send the complete health summary when state or change_threshold metrics change."""
        print("🔄 Evaluating complete network state for changes")
        if not self.send_summary_alert(
            devices, include_schedule=False, evaluate_change_thresholds=True
        ):
            self.had_error = True

def main():
    """Main function"""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    alerts = NFAAlerts(script_dir)

    lock_path = alerts.state_dir / ".check-alerts.lock"
    try:
        alert_lock = lock_path.open("a+")
        fcntl.flock(alert_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, BlockingIOError) as exc:
        print(f"Alert evaluation is already running or could not be locked: {exc}")
        return 75

    if len(sys.argv) > 1 and sys.argv[1] == "--assets-only":
        if not alerts.config:
            return 0 if alerts.notifications_disabled else 1
        return 0 if alerts.check_fabric_availability() else 1

    if len(sys.argv) > 1:
        # Specific device check (for debugging)
        device = sys.argv[1]
        if not alerts.config:
            return 0 if alerts.notifications_disabled else 1
        if alerts.monitor_is_stale():
            return 1
        alerts.run_manifest = alerts.load_run_manifest()
        if alerts.run_manifest is False:
            return 1
        print(f"Checking alerts for device: {device}")
        try:
            alerts.check_hardware_alerts(device)
            alerts.check_system_alerts(device)
            alerts.check_system_watchdog_alerts(device)
            alerts.check_network_alerts(device)
            alerts.check_log_alerts(device)
        except Exception as exc:
            print(f"❌ Alert evaluation failed for {device}: {exc}")
            alerts.had_error = True
        return 1 if alerts.had_error else 0

    return 0 if alerts.check_all_devices() else 1

if __name__ == "__main__":
    sys.exit(main())
