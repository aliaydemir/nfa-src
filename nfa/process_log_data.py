#!/usr/bin/env python3
"""
Log Analysis Script
Processes collected log data and generates severity-based analysis

Copyright (c) 2024 LLDPq Project
Licensed under MIT License - see LICENSE file for details
"""

import os
import re
import json
import html
import tempfile
import time
from datetime import datetime, timedelta, timezone
from collections import defaultdict
import analysis_events
from collection_freshness import (
    asset_snapshot_is_valid,
    is_current_collection,
    mark_html_collection_unavailable,
    read_asset_snapshot,
    read_collection_outcomes,
)
import export_artifacts
from log_lines import LOST_BY_A_BOND, at_once
from report_time import local_time

try:
    from device_names import canonical
except Exception:
    def canonical(_n):
        return _n


def json_for_inline_script(value):
    """Serialize JSON without allowing data to terminate the script element.

    Compact separators: this blob embeds the whole log corpus into the page,
    so indentation would roughly double the document size at fabric scale.
    """
    return (
        json.dumps(value, separators=(",", ":"))
        .replace('&', r'\u0026')
        .replace('<', r'\u003c')
        .replace('>', r'\u003e')
    )

def _atomic_write(path, content):
    """Publish via tmp+fsync+rename so readers never observe partial files."""
    directory = os.path.dirname(path) or "."
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{os.path.basename(path)}.", dir=directory
    )
    try:
        mode = (os.stat(path).st_mode & 0o7777) if os.path.exists(path) else 0o664
        # Web-served output: nginx must always retain read access.
        os.fchmod(descriptor, mode | 0o644)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise

class LogAnalyzer:
    # An explicit priority is only trustworthy as a structured field.
    _PRIORITY_FIELD_RE = re.compile(r'(?:^|\s)PRIORITY=([0-7])(?=\s|$)')
    _SYSLOG_PRI_RE = re.compile(r'^<(\d{1,3})>')

    SEVERITY_RANK = {'info': 0, 'warning': 1, 'error': 2, 'critical': 3}
    # Sections the collector gathers with journalctl --priority=0..3.
    SEVERITY_FLOOR_BY_SECTION = {
        'SYSTEM_CRITICAL_LOGS': 'error',
        'JOURNALCTL_PRIORITY_LOGS': 'error',
    }
    WARNING_SECTION = 'JOURNALCTL_WARNING_LOGS'
    # The link to the disk of a running switch is lost (action 0xe: made anew from the ground), and it has left its bus:
    # "disabled" says kernel 5.10, and "disable device" the later 6.1, as a warning
    DISK_GONE = r'\bata\d+(?:(?:\.\d+)?: exception emask .*\baction 0xe frozen|\.\d+: disable(?:d| device)\s*$)'
    # switchd: "sync_port.c:1036 WARN swp1: set port fec=0x2 failed. err=1"
    _SWITCHD_RE = re.compile(r'\bswitchd\[\d+\]: [\w./-]+:\d+ (?:(CRIT|ERR|WARN) )?')
    SWITCHD_LEVELS = {'CRIT': 'critical', 'ERR': 'error', 'WARN': 'warning'}
    AGE_RECENT_MINUTES = 30
    AGE_AGING_MINUTES = 120

    def __init__(self, data_dir="monitor-results"):
        self.data_dir = data_dir
        self.log_data_dir = os.path.join(data_dir, "log-data")
        self.log_analysis = defaultdict(lambda: {"critical": [], "warning": [], "error": [], "info": []})
        self.log_counts = defaultdict(lambda: {"critical": 0, "warning": 0, "error": 0, "info": 0})
        self.seen_events = defaultdict(dict)
        self.source_status = defaultdict(dict)
        # Lines the collector counted and left out of a device's sample.
        self.left_out = defaultdict(dict)
        self.device_clocks = {}
        self.arrived = {}       # device -> when its sample was written here
        self.expected_devices = set()
        self.current_devices = set()
        self.collection_status = "current"
        # Modification time of the newest processed log sample, so the report
        # can show data age rather than report-generation time.
        self.newest_sample_mtime = None
        
        # Patterns that should NOT be critical (demoted to warning)
        # These are transient issues, not real critical problems
        self.excluded_from_critical = [
            r'sx_sdk.*bulk_counter',           # ASIC counter read errors
            r'bulk-cntr.*ioctl.*failed',       # Driver busy errors
            r'bulk-read.*transaction',         # Transaction errors
            r'device or resource busy',        # Resource busy
            r'port-counter-transaction',       # Port counter transaction errors
            r'\bsysmonitor\b.*: free memory no longer ',  # good news that it files as critical
            r'\bsmond\b.*: state changed from unknown to ok\s*$',  # every sensor, after each start
            # The USB hub of the switch itself, at a boot: Cumulus Linux 5.11
            # calls it harmless (known issue 4134447). It is no port of the fabric.
            r'\busb (?:usb\d+|\d+-[\d.]+)-port\d+: connect-debounce failed',
            # NVUE looks which images are installed (nv show system image), and that partition is in use
            r"\bkernel: .*: can't mount, would change ro state",
            # Somebody asked NVUE for something that is not configured: FRR has no answer, and what it said stands in the next line
            r'\bcue_frr_v1\.native native\.py:\d+(?: unable to parse vtysh output:| %.*)?\s*$',
            # zebra files as an error that it heard of the mode in which the switch works on, as at the end of a maintenance
            r'\bfrrcsm: \.+ got start mode ',
            # A login in the very second in which logrotate turns this file over, on the first of a month at midnight: a scan is one
            r'\bsshd\b.*\bpam_lastlog\S*: unable to open /var/log/btmp: no such file',
            # What ntpsec says of the configuration that NVUE writes for it, at each start of a switch
            r'\bntpd\b.*: config: restrict (?:notrap|nopeer) ignored',
            r'\bntpd\b.*: statistics directory \S+ does not exist or is unwriteable, error no such file',
            # A process that ended while somebody's pidof looked at it
            r"\bpidof\b.*: can't read from \d+/stat",
            # Each member of a bond, at every start of a switch and when NVUE makes the bond: a port
            # has to be down before it is put in, and its link is looked at a moment after that
            r'\benslaving as an? (?:active|backup) interface with an? (?:up|down) link',
            # A start: the driver of a Spectrum-4 resets the chip by its PCI link, and a SATA port without a disk is "down"
            # (0 and 4: no device there). That of a disk which is gone writes the same, and a second line: see below
            r'\bsxd_kernel: .*\breset-flow: set bridge link down',
            r'\bata\d+(?:\.\d+)?: sata link down \(sstatus [04] ',
            # Once a day: the leap seconds that an image came with have a date, and no new one is planned
            r'\bntpd\b.*: clock: leapsecond file \(.*\): (?:expired|will expire) ',
            # A server that restarts. The kernel says the same of the port itself
            r'\bptp4l\b.*\bport \d+(?: \(\S+\))?: link down\s*$',
            # Who only looks whether port 22 is open: a monitoring system, a scanner
            r'\bsshd\b.*: (?:fatal: timeout before authentication for |error: kex_exchange_identification: )',
            # A switch without PoE that is asked by SNMP, every five minutes: 5.0 to 5.9.1 (known issue 3895042)
            r'\bsudo\b.*\bsnmp : command not allowed .*command=/usr/cumulus/bin/poectl\b',
            # At a start, before the others are there: smond counts the services, and rsyslog has no VRF yet
            # (known issue 3915878, "no functional impact")
            r'\bsmond\b.*\bservicesstatus initial state is bad: ',
            r'\brsyslogd\b.*: (?:create udp socket bound to device failed: no such device|no udp socket could successfully be initialized)',
            # A cl-support of a Spectrum-4 (known issue 4139511: "You can safely ignore this issue")
            r'\bmlxsw_minimal \S+: (?:could not acquire lock|reg cmd access failed \(reg_id=900a\(mtmp\),type=query\))',
        ]
        
        # Patterns to completely ignore (not even counted as info)
        # These are our own monitoring commands or noise
        self.skip_patterns = [
            r'ethtool -m swp',               # Our optical monitoring commands
            r'cumulus.*sudo.*ethtool',       # sudo logs from our monitoring
            # Matched against the lower-cased line.
            r'cumulus.*command=.*ethtool',   # sudo command logs
            r'cumulus.*command=.*l1-show',   # sudo l1-show commands
            r'cumulus.*command=.*sensors',   # sudo sensors commands
            r'sudo.*\bnvue\s*:.*command=',    # NVUE running our "nv show" calls
            r'pam_unix.*session opened',     # PAM session logs
            r'pam_unix.*session closed',     # PAM session logs
            r'connection collision resolution',  # Normal BGP behavior
        ]
        
        # Enhanced severity patterns for network infrastructure
        self.severity_patterns = {
            'critical': [
                r'\b(emerg(?:ency)?|alert|crit(?:ical)?|panic|fatal|disaster|catastrophic)\b',
                r'\b(failed|failure|error|exception|crash|abort)\b.*\b(critical|severe)\b',
                r'\b(down|offline|unreachable|disconnected)\b.*\b(interface|link|connection|peer|neighbor)\b',
                r'\b(interface|link|connection|peer|neighbor)\b.*\b(down|offline|unreachable|disconnected)\b',
                r'\b(kernel panic|segmentation fault|out of memory|disk full)\b',
                self.DISK_GONE,
                # Network-specific critical patterns
                r'\b(ospf.*down|routing.*failed|switching.*failed)\b',
                # "[BGP-LLDP]" is the name of a part of FRR: "hostapd state down"
                r'^(?!.*\[bgp-lldp\]).*\bbgp.*down\b',
                # clagd also says when a conflict is over or of no account
                r'\b(mlag.*failed|clag.*conflict(?! (?:cleared|ignored))|spanning.*tree.*blocked)\b',
                r'\bpeer switch is no longer active\b',
                r'\b(switchd.*died|nvued.*crashed|frr.*stopped)\b',
                r'\b(hardware.*fault|transceiver.*failed|port.*failed)\b',
                r'\b(thermal event|fan direction mismatch)\b',     # smond
            ],
            'warning': [
                r'\b(warning|warn|caution)\b',
                r'\b(high|elevated|unusual|abnormal)\b.*\b(usage|load|temperature|traffic)\b',
                r'\b(timeout|retry|retransmit|flap|unstable)\b',
                r'\b(deprecat|obsolet|unsupport)\b',
                # Network-specific warning patterns
                r'\b(bgp.*flap|neighbor.*timeout|routing.*convergence)\b',
                r'\b(stp.*topology.*change|vlan.*inconsistent|suspended due to vlan inconsistencies)\b',
                r'\b(mlag.*mismatch|bond.*degraded|link.*unstable)\b',
                r'\b(no longer dual connected|backup connection lost)\b',
                r'\b(high.*utilization|buffer.*full|queue.*overflow)\b',
                r'\b(authentication.*failed|permission.*denied)\b',
            ],
            'error': [
                r'\b(error|err|exception|fault|fail(?:ed|ure)?)\b',
                r'\b(invalid|illegal|unauthorized|forbidden|denied)\b',
                r'\b(corrupt|damaged|broken|malformed)\b',
                r'\b(cannot|unable|refused|rejected)\b',
                r'\b(not in sudoers|incorrect password attempts?|command not allowed)\b',
                # Network-specific error patterns
                r'\b(config.*error|nv.*set.*failed|commit.*failed)\b',
                r'\b(route.*unreachable|arp.*failed|mac.*learning.*failed)\b',
                r'\b(vxlan.*error|tunnel.*failed|encap.*error)\b',
            ],
            'info': [
                r'\b(info|information|notice|debug|trace)\b',
                r'\b(start|started|stop|stopped|restart|reload)\b',
                r'\b(up|online|connected|established|ready)\b',
                r'\b(configured|enabled|disabled|updated)\b',
                # Network-specific info patterns
                r'\b(bgp.*established|neighbor.*up|route.*learned)\b',
                r'\b(interface.*up|link.*up|carrier.*detected)\b',
                r'\b(mlag.*sync|clag.*active|stp.*forwarding)\b',
                r'\b(config.*applied|nv.*set.*success|commit.*complete)\b',
            ]
        }

        self.section_names = (
            'FRR_ROUTING_LOGS',
            'SWITCHD_LOGS',
            'NVUE_CONFIG_LOGS',
            'MSTPD_STP_LOGS',
            'CLAGD_MLAG_LOGS',
            'AUTH_SECURITY_LOGS',
            'SYSTEM_CRITICAL_LOGS',
            'JOURNALCTL_PRIORITY_LOGS',
            'JOURNALCTL_WARNING_LOGS',
            'DMESG_HARDWARE_LOGS',
            'NETWORK_INTERFACE_LOGS',
        )

    @classmethod
    def _syslog_priority_severity(cls, line):
        """Return RFC 5424 severity for an explicit priority field.

        A real priority arrives as structured data: journald's ``PRIORITY=N``
        or the ``<PRI>`` prefix of a syslog frame.  Matching the word
        "priority" anywhere in the message classified ordinary text such as
        ``local-priority: 1`` or ``port swp5 priority=0`` as Critical, and did
        so before the critical patterns ran, which also let a genuine kernel
        panic carrying "priority = 7" fall through to Info.
        """
        match = cls._PRIORITY_FIELD_RE.search(line)
        if match:
            priority = int(match.group(1))
        else:
            match = cls._SYSLOG_PRI_RE.match(line)
            if not match:
                return None
            pri = int(match.group(1))
            if pri > 191:  # facility 23 is the highest valid value
                return None
            priority = pri % 8
        if priority <= 2:
            return 'critical'
        if priority == 3:
            return 'error'
        if priority == 4:
            return 'warning'
        return 'info'

    def _apply_section_floor(self, severity, section):
        """Raise severity to the floor guaranteed by the collecting command.

        ``journalctl --priority=0..3`` has already filtered these sections to
        err-or-worse.  The collector emits short-format output, which drops the
        numeric priority, so this is the only place that judgement survives —
        without it a line matching no keyword is filed as Info.
        """
        floor = self.SEVERITY_FLOOR_BY_SECTION.get(section)
        if not floor:
            return severity
        if self.SEVERITY_RANK[severity] < self.SEVERITY_RANK[floor]:
            return floor
        return severity

    def _own_level(self, severity, line_lower, section):
        """The level a daemon wrote into its line. An error that it calls
        critical itself is: "ERROR: ... Critical firmware initialization failure"."""
        if severity == 'error' and re.search(r'(?<!non-)\bcritical\b', line_lower):
            severity = 'critical'
        return self._apply_section_floor(severity, section)

    def categorize_log_line(self, line, section=None):
        """Categorize a log line by severity"""
        line_lower = line.lower()
        
        # First check if this should be completely skipped (our own monitoring noise)
        for pattern in self.skip_patterns:
            if re.search(pattern, line_lower):
                return None  # Skip completely, don't count at all
        
        # Then check if this should be excluded from critical
        # These are transient issues that look critical but aren't
        for pattern in self.excluded_from_critical:
            if re.search(pattern, line_lower):
                return 'info'     # These are just noise, not real warnings

        # A bond that loses a member, or the last of them: a server that restarts writes both, and the kernel calls them
        # information. A link of the plan that is down is a failed row of LLDP. Where a whole rack goes dark they are
        # critical: _raise_lost_rack()
        if LOST_BY_A_BOND.search(line):
            if re.search(r'\bpeerlink: ', line):
                return 'critical'       # no server writes it, and one that is back before the scan stands on no page
            return self._apply_section_floor('warning', section)

        # What somebody runs with sudo is no event by the words in it: "sudo
        # systemctl reset-failed" was an error. A refusal stands before it.
        if re.search(r'\bsudo(?:\[\d+\])?: ', line):
            line = re.split(r'COMMAND=|\(command continued\)', line, maxsplit=1)[0]
            line = re.sub(r'\bPWD=[^;]*', '', line)     # nor by the folder it is run in
            line_lower = line.lower()

        # An explicit syslog priority is authoritative.  In particular,
        # priority 3 is Error and must not be grouped with Warning.
        priority_severity = self._syslog_priority_severity(line)
        if priority_severity:
            return priority_severity

        # journalctl --priority=4..4 collected this section: every line in it
        # is a warning, whatever words it uses ("error", "failed"). But one.
        if section == self.WARNING_SECTION:
            return 'critical' if re.search(self.DISK_GONE, line_lower) else 'warning'
        
        # nvued writes its own level, and a DEBUG line prints whole settings:
        # "{'state': 'disabled', 'timeout': 600}". The `nv config diff` of the
        # nightly Config Scan was a warning on every switch by that word. What
        # it warns about ("Failed to get leakage sensors") is no error. Its own
        # file, which is read while it is stopped, has no process number.
        nvued = re.search(r'\bnvued(?:\[\d+\])?:\s+(debug|warning|error):', line_lower)
        if nvued:
            return self._own_level('info' if nvued.group(1) == 'debug' else nvued.group(1), line_lower, section)

        # switchd writes its own level as well, and none for information. A port
        # that it only warns about was critical by the words "port" and
        # "failed", and so was "Interface is admin down, no flap needed".
        switchd = self._SWITCHD_RE.search(line)
        if switchd:
            severity = self.SWITCHD_LEVELS.get(switchd.group(1))
            if not severity:
                # Two of these lines are more: a port taken down by the link flap
                # protection (an error up to 5.5), and the end of switchd, with
                # which every port goes down.
                severity = ('error' if re.search(r'\bflapped more than \d+ times\b', line_lower)
                            else 'warning' if 'switchd terminating' in line_lower else 'info')
            return self._own_level(severity, line_lower, section)

        # rsyslog explains a closed forwarding connection in a long sentence
        # ("... shuts down or aborts a connection ..."). It is about the remote
        # log server, not a fabric link or peer, and journald files it as err.
        if re.search(r'\brsyslogd\b.*\bom(?:fwd|relp)\b', line_lower):
            return self._apply_section_floor('error', section)

        # Check critical patterns first (highest priority)
        for pattern in self.severity_patterns['critical']:
            if re.search(pattern, line_lower):
                return 'critical'
        
        # Error outranks Warning.  Checking Warning first caused strings such
        # as "error ... warning threshold" to be understated.
        matched = 'info'
        for pattern in self.severity_patterns['error']:
            if re.search(pattern, line_lower):
                matched = 'error'
                break
        else:
            for pattern in self.severity_patterns['warning']:
                if re.search(pattern, line_lower):
                    matched = 'warning'
                    break

        return self._apply_section_floor(matched, section)
    
    def parse_timestamp(self, line):
        """Extract timestamp from log line if available"""
        # Common timestamp patterns
        timestamp_patterns = [
            # ISO-8601, preserving an optional timezone for display/export.
            r'(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)',
            r'(\w{3}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})',  # Nov 15 14:30:22
            r'(\d{2}:\d{2}:\d{2})',                     # 14:30:22
        ]
        
        for pattern in timestamp_patterns:
            match = re.search(pattern, line)
            if match:
                return match.group(1)
        return None
    
    SYSLOG_MONTHS = {name: number for number, name in enumerate(
        ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct',
         'Nov', 'Dec'), 1)}

    # What the collector leaves out of the sample of a device, and how the
    # report names it.
    LEFT_OUT_KINDS = {
        'PORT_COUNTER_SESSIONS': (
            'lines the switch SDK wrote when two readers asked for the port '
            'counters at once (sx_sdk BULK_COUNTER)'
        ),
        # Not a marker of its own: the sum of what the collector wrote after
        # the lines it kept (__NFA_LOG_MORE__).
        'REPEATED_LINES': (
            'repeats of a line below, which says how many there were,'
        ),
    }

    def _record_left_out(self, device_name, line):
        """Keep how many lines the collector left out of a device's sample.

        They are no events of the device: the count is told beside the
        coverage of the collection.
        """
        match = re.fullmatch(r'__NFA_LOG_LEFT_OUT__:([A-Z0-9_]+):(\d+)', line.strip())
        if not match:
            return False
        kind, count = match.group(1), int(match.group(2))
        if kind in self.LEFT_OUT_KINDS and kind != 'REPEATED_LINES' and count > 0:
            self.left_out[device_name][kind] = max(
                count, self.left_out[device_name].get(kind, 0))
        return True

    @staticmethod
    def _more_alike(line):
        """How many more lines like the one before it a section's window held.

        Of the lines that differ only in their numbers a section keeps the
        newest few; the collector writes this after the newest of them. Not a
        marker: ``None``.
        """
        match = re.fullmatch(r'__NFA_LOG_MORE__:(\d+)', line.strip())
        return int(match.group(1)) if match else None

    def device_repeats(self):
        """{device: {severity: lines}}: what the entries of a device stand for
        beyond themselves, for the devices that have such lines."""
        repeats = {}
        for device, severities in self.log_analysis.items():
            counts = {
                severity: sum(entry.get('repeats', 0) for entry in entries
                              if isinstance(entry, dict))
                for severity, entries in severities.items()
            }
            if any(counts.values()):
                repeats[device] = counts
        return repeats

    def left_out_summary(self):
        """{kind: {lines, devices}} over the devices of this collection."""
        summary = {}
        for kinds in self.left_out.values():
            for kind, count in kinds.items():
                entry = summary.setdefault(kind.lower(), {'lines': 0, 'devices': 0})
                entry['lines'] += count
                entry['devices'] += 1
        repeats = self.device_repeats()
        if repeats:
            summary['repeated_lines'] = {
                'lines': sum(sum(counts.values()) for counts in repeats.values()),
                'devices': len(repeats),
            }
        return dict(sorted(summary.items()))

    def _record_device_clock(self, device_name, line):
        """Keep the clock the device reported when its logs were collected."""
        match = re.fullmatch(
            r'__NFA_LOG_CLOCK__:(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4})',
            line.strip(),
        )
        if not match:
            return False
        try:
            self.device_clocks[device_name] = datetime.strptime(
                match.group(1), '%Y-%m-%dT%H:%M:%S%z')
        except ValueError:
            pass
        return True

    def parse_timestamp_to_datetime(self, line, clock=None):
        """Return only an unambiguous, timezone-aware timestamp.

        Syslog month/day timestamps have no year or timezone, and bare times
        have neither.  Guessing their age can silently demote a fresh incident,
        especially around year rollover or when the switch timezone differs
        from the report host.  A syslog timestamp at the start of the line is
        therefore read only with ``clock``, the device's own clock at
        collection, which supplies both.
        """
        match = re.search(
            r'(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}'
            r'(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2}))',
            line,
        )
        if match:
            value = match.group(1).replace(',', '.')
            if value.endswith('Z'):
                value = value[:-1] + '+00:00'
            value = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', value)
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return None
            return parsed if parsed.tzinfo is not None else None
        if clock is None or clock.tzinfo is None:
            return None
        match = re.match(
            r'\s*([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{2}):(\d{2}):(\d{2})\b', line)
        if not match or match.group(1) not in self.SYSLOG_MONTHS:
            return None
        month = self.SYSLOG_MONTHS[match.group(1)]
        day, hour, minute, second = (int(part) for part in match.groups()[1:])
        # The newest year that does not put the event after the device clock:
        # a December line read in January belongs to the year before.
        for year in (clock.year, clock.year - 1):
            try:
                parsed = datetime(year, month, day, hour, minute, second,
                                  tzinfo=clock.tzinfo)
            except ValueError:
                continue
            if parsed <= clock + timedelta(days=1):
                return parsed
        return None

    @staticmethod
    def _normalized_event_line(line):
        """Normalize insignificant whitespace for cross-section deduplication."""
        return re.sub(r'\s+', ' ', line).strip()

    # Match the kinds that _nfa_log_newest in monitor.sh counts together.
    # A time, PID or file descriptor can change. Addresses and port names
    # identify a different stream of messages.
    _LOG_TOKEN = re.compile(
        r'(?:swp|eth|bond|vlan|vni|vxlan)[0-9]+(?:s[0-9]+)?(?:\.[0-9]+)?'
        r'|[0-9]+(?:\.[0-9]+){3}|[0-9A-Fa-f.]*:[0-9A-Fa-f.]*:[0-9A-Fa-f:.]*|[0-9]+')

    @classmethod
    def _repeat_key(cls, line):
        def substitute(match):
            token = match.group()
            return '#' if token.isdecimal() or re.fullmatch(r'[0-9]+:[0-9]+:[0-9.]+', token) else token

        return cls._LOG_TOKEN.sub(substitute, line)

    # As one alert on more than five switches is one message
    MANY_DEVICES = 5

    def shared_lines(self):
        """The lines that more than five switches wrote: [(severity, text, {device: how often})].

        A log server that restarts makes every switch write the same two lines.
        The time, the name of the switch and the numbers that change do not count.
        """
        groups = {}
        for device, categories in self.log_analysis.items():
            for severity in ("critical", "error", "warning"):
                for entry in categories.get(severity, []):
                    text = re.sub(r'^(?:\d{4}-\d{2}-\d{2}[T ]\S+|\w{3}\s+\d+\s+[\d:]+)\s+\S+\s+', '', entry['message'])
                    said, devices = groups.setdefault((severity, self._repeat_key(text)), (text, defaultdict(int)))
                    devices[device] += 1
        shared = [(severity, text, dict(devices)) for (severity, _key), (text, devices) in groups.items()
                  if len(devices) > self.MANY_DEVICES]
        return sorted(shared, key=lambda item: (-len(item[2]), item[1]))

    @staticmethod
    def _section_marker(line):
        """Recognize only an exact collector section heading.

        A normal log message is allowed to end in a colon; the old broad
        ``line.endswith(':')`` test discarded those messages.
        """
        candidate = line.strip()
        candidate = re.sub(r'^=+\s*', '', candidate)
        candidate = re.sub(r'\s*=+$', '', candidate)
        candidate = candidate.rstrip(':').strip()
        return candidate

    def _record_source_status(self, device_name, line):
        match = re.fullmatch(
            r'__NFA_LOG_SOURCE_STATUS__:([A-Za-z0-9_.-]+):(OK|ERROR|UNAVAILABLE)',
            line.strip(),
            re.IGNORECASE,
        )
        if not match:
            return False
        source, status = (part.upper() for part in match.groups())
        previous = self.source_status[device_name].get(source)
        precedence = {'OK': 1, 'UNAVAILABLE': 2, 'ERROR': 3}
        if previous is None or precedence[status] >= precedence.get(previous, 0):
            self.source_status[device_name][source] = status
        return True

    @staticmethod
    def _is_placeholder_line(line):
        """Skip collector placeholders without swallowing real error text."""
        normalized = re.sub(r'\s+', ' ', line).strip().lower()
        if normalized in {
            '-- no entries --',
            'no entries',
            'not available',
            'no system critical logs',
            'no high priority journal logs',
            'no warning journal logs',
            'no critical hardware logs',
            'no interface state changes',
        }:
            return True
        return bool(re.fullmatch(
            r'(?:no recent .+|no .+ (?:issues|entries)|'
            r'(?:frr service/|switchd service/)?log not available|'
            r'.+ log not found|log not found)',
            normalized,
        ))
    
    def age_bucket(self, log_datetime, clock=None):
        """Classify how old an event is, on the clock of the switch where it
        was sent along: one without NTP can be hours off.

        Age is reported next to severity instead of being folded into it.
        Demoting by age moved a real incident out of the Critical count an
        operator filters on — a kernel panic two hours old is still a kernel
        panic.  It was also applied inconsistently: only switches whose
        journal timestamps carry a timezone were ever demoted, so identical
        events on two switches were classified differently.
        """
        if log_datetime is None or log_datetime.tzinfo is None:
            return 'unknown'

        age_minutes = (
            (clock or datetime.now(timezone.utc)) - log_datetime.astimezone(timezone.utc)
        ).total_seconds() / 60
        # Clock skew can date an event in the future; treat it as current
        # rather than inventing a bucket for it.
        if age_minutes < self.AGE_RECENT_MINUTES:
            return 'recent'
        if age_minutes < self.AGE_AGING_MINUTES:
            return 'aging'
        return 'historical'
    
    def process_device_logs(self, device_name, log_file_path):
        """Process logs for a single device"""
        if not os.path.exists(log_file_path):
            print(f"⚠️  Log file not found: {log_file_path}")
            return False
        
        
        try:
            with open(log_file_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                self.arrived[device_name] = os.fstat(f.fileno()).st_mtime
                
            # Split into sections based on log type markers
            sections = {section: [] for section in self.section_names}
            # (section, index of the line in it) -> lines like it left out
            more_alike = {}
            last_kept = None

            current_section = None
            for line in content.split('\n'):
                line = line.strip()
                if not line:
                    continue

                more = self._more_alike(line)
                if more is not None:
                    if last_kept is not None and more > 0:
                        more_alike[last_kept] = more
                    last_kept = None
                    continue
                last_kept = None

                # Source-status markers are coverage metadata, not events.
                if self._record_source_status(device_name, line):
                    continue
                if self._record_device_clock(device_name, line):
                    continue
                if self._record_left_out(device_name, line):
                    continue

                # Match exact section labels only. A real message such as
                # "fatal error:" must remain available to the classifier.
                marker = self._section_marker(line)
                if marker in self.section_names:
                    current_section = marker
                    continue
                
                # Skip non-informative lines
                if len(line) < 5 or self._is_placeholder_line(line):
                    continue
                
                if current_section:
                    sections[current_section].append(line)
                    last_kept = (current_section, len(sections[current_section]) - 1)
            
            # A journal can contain several identical messages within one
            # second. Match their occurrences across overlapping sections,
            # keeping as many actual rows as the fullest sample retained.
            events = self.seen_events[device_name]
            windows = []
            for section_name, lines in sections.items():
                occurrences = defaultdict(int)
                extras = {}
                windows.append((section_name, occurrences, extras))
                for index, line in enumerate(lines):
                    if len(line.strip()) < 5:  # Skip very short lines
                        continue
                    
                    severity = self.categorize_log_line(line, section_name)
                    
                    # Skip if severity is None (monitoring noise)
                    if severity is None:
                        continue

                    normalized_line = self._normalized_event_line(line)
                    rows = events.setdefault(normalized_line, [])
                    occurrences[normalized_line] += 1
                    if (section_name, index) in more_alike:
                        extras[normalized_line] = more_alike[section_name, index]
                    if occurrences[normalized_line] <= len(rows):
                        # The section of the daemon went by the words of the
                        # line; the switch itself may have filed it higher.
                        row = rows[occurrences[normalized_line] - 1]
                        filed = section_name == self.WARNING_SECTION or section_name in self.SEVERITY_FLOOR_BY_SECTION
                        if filed and self.SEVERITY_RANK[severity] > self.SEVERITY_RANK[row['severity']]:
                            self.log_analysis[device_name][row['severity']].remove(row)
                            self.log_counts[device_name][row['severity']] -= 1
                            row['severity'] = severity
                            self.log_analysis[device_name][severity].append(row)
                            self.log_counts[device_name][severity] += 1
                        continue
                    
                    timestamp = self.parse_timestamp(line)
                    clock = self.device_clocks.get(device_name)
                    log_datetime = self.parse_timestamp_to_datetime(line, clock)
                    
                    log_entry = {
                        'timestamp': timestamp,
                        'section': section_name,
                        'message': line.strip(),
                        'severity': severity,
                        'age': self.age_bucket(log_datetime, clock),
                        'repeats': 0,
                    }
                    rows.append(log_entry)
                    
                    self.log_analysis[device_name][severity].append(log_entry)
                    self.log_counts[device_name][severity] += 1

            # The compressed counter covers the whole message family in
            # its window. Older collectors could read the priority window
            # after several more events arrived. Even if both three-row
            # tails have shifted, their hidden prefixes still overlap.
            if more_alike:
                kinds = {message: self._repeat_key(message) for message in events}
                visible = defaultdict(int)
                for message, rows in events.items():
                    visible[kinds[message]] += len(rows)
                fullest = {}
                # The two priority ranges are disjoint, even if an application
                # logged the same text at both levels. Together they form one
                # sample to compare with the service-specific reads.
                priorities = defaultdict(int)
                for section, counts, extras in windows:
                    kept = defaultdict(int)
                    for message, count in counts.items():
                        kept[kinds[message]] += count
                    if section in ('JOURNALCTL_PRIORITY_LOGS', 'JOURNALCTL_WARNING_LOGS'):
                        for kind, count in kept.items():
                            priorities[kind] += count
                        for message, hidden in extras.items():
                            priorities[kinds[message]] += hidden
                    for message, hidden in extras.items():
                        kind = kinds[message]
                        total = kept[kind] + hidden
                        if kind not in fullest or total >= fullest[kind][0]:
                            fullest[kind] = total, message
                for kind, (total, message) in fullest.items():
                    # Every retained occurrence already contributes one.
                    events[message][-1]['repeats'] = max(0, max(total, priorities[kind]) - visible[kind])

            self._raise_lost_rack(device_name)
            return True
        
        except Exception as e:
            print(f"❌ Error processing logs for {device_name}: {e}")
            return False

    def _bonds_to_switches(self, device_name, lines):
        """The bonds of these *lines* with a cable to a switch of the inventory, by the last LLDP check."""
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(self.data_dir)), 'lldp-results', 'lldp_neighbors.json'), encoding='utf-8') as handle:
                ends = json.load(handle)['neighbors'].get(device_name) or {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return set()
        switches = {str(name).casefold().partition('.')[0] for name in self.expected_devices or self.current_devices}
        members = filter(None, (re.match(r'kernel: ([^\s:]+): \(slave (\S+)\)', text) for _at, text in lines))
        return {match[1] for match in members if str((ends.get(match[2]) or {}).get('device')).casefold().partition('.')[0] in switches}

    def _raise_lost_rack(self, device_name):
        """The bonds of three servers and more that went within ten minutes: no server that restarts, and no other page
        knows of servers that the plan does not have. And a bond to other switches that lost its last cable: when it is
        back before the scan, it stands on no page either."""
        rows, clock = {}, self.device_clocks.get(device_name)
        for row in self.log_analysis[device_name]['warning'] + self.log_analysis[device_name]['error']:     # by the section of the line
            lost, at = LOST_BY_A_BOND.search(row['message']), self.parse_timestamp_to_datetime(row['message'], clock)
            line = re.search(r'\bkernel: (?:\[[^\]]*\] )?(.*)', row['message'])
            if lost and line and at:
                rows.setdefault((at.timestamp(), 'kernel: ' + line[1]), []).append(row)
        gone = {line[1].split(': ')[1] for line in rows if 'without any active interface' in line[1]} & self._bonds_to_switches(device_name, rows)
        for lines in at_once(list(rows), lines_at_least=3, seconds=600)[0] + [     # one cable to this switch is one line or two
                [line for line in rows if line[1].split(': ')[1] == bond] for bond in sorted(gone)]:
            for row in (row for line in lines for row in rows[line] if row['severity'] != 'critical'):
                for severity, change in ((row['severity'], -1), ('critical', 1)):
                    self.log_counts[device_name][severity] += change
                self.log_analysis[device_name][row['severity']].remove(row)
                self.log_analysis[device_name]['critical'].append(row)
                row['severity'] = 'critical'

    def coverage_summary(self):
        """Return machine-readable log collection coverage metadata."""
        expected_devices = self.expected_devices or self.current_devices
        source_error_devices = {
            device for device, statuses in self.source_status.items()
            if any(status == 'ERROR' for status in statuses.values())
        }
        partial_devices = sorted(
            (set(expected_devices) - self.current_devices) | source_error_devices
        )
        unsupported_sources = {
            device: sorted(
                source for source, status in statuses.items()
                if status == 'UNAVAILABLE'
            )
            for device, statuses in sorted(self.source_status.items())
            if any(status == 'UNAVAILABLE' for status in statuses.values())
        }
        return {
            'expected_devices': sorted(expected_devices),
            'current_devices': sorted(self.current_devices),
            'partial': bool(partial_devices),
            'partial_devices': partial_devices,
            'unsupported_sources': unsupported_sources,
        }

    def _devices_worst_first(self):
        # One critical line is behind the info lines of a hundred others in the totals
        return sorted(self.log_counts.items(), key=lambda x: (
            *(-x[1][severity] for severity in ("critical", "error", "warning", "info")), x[0]))

    def generate_html_report(self):
        """Generate HTML report for log analysis"""
        print("Generating log analysis HTML report...")

        coverage = self.coverage_summary()
        sample_note = ""
        left_out = self.left_out_summary()
        if left_out:
            sample_note = '<div class="sample-note">Not in the sample: ' + '; '.join(
                html.escape(
                    f"{entry['lines']:,} {self.LEFT_OUT_KINDS[kind.upper()]} "
                    f"on {entry['devices']} device(s)")
                for kind, entry in left_out.items()
            ) + ('. They are counted and left out so that they do not push '
                 'other lines out of the newest ones.</div>')
        coverage_partial_attr = 'true' if coverage['partial'] else 'false'
        partial_devices_attr = html.escape(
            json.dumps(coverage['partial_devices'], separators=(',', ':')),
            quote=True,
        )

        # Visible partial/stale banner so a broken or partial collection is
        # never mistaken for a fully-healthy fabric.
        coverage_banner = ""
        if self.collection_status != "current":
            coverage_banner = (
                '<div class="coverage-banner">Log collection is currently '
                'unavailable for this fabric — the counts below do not reflect '
                'live device state.</div>'
            )
        elif coverage['partial']:
            missing = coverage['partial_devices']
            coverage_banner = (
                '<div class="coverage-banner">Partial collection: '
                + html.escape(
                    f"{len(missing)} device(s) missing or errored"
                    + (" (" + ", ".join(missing[:20])
                       + (f", +{len(missing) - 20} more" if len(missing) > 20 else "") + ")" if missing else "")
                )
                + '. Counts below cover only what could be collected.'
                '</div>'
            )

        # Show data age (newest sample), not report-generation time.
        data_timestamp = local_time(self.newest_sample_mtime or time.time())

        # Calculate totals
        total_devices = len(self.log_counts)
        totals = {"critical": 0, "warning": 0, "error": 0, "info": 0}
        
        for device_counts in self.log_counts.values():
            for severity in totals:
                totals[severity] += device_counts[severity]
        
        html_content = f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <script src="/css/theme.js"></script>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Log Analysis Results</title>
    <link rel="shortcut icon" href="/png/favicon.ico">
    <link rel="stylesheet" type="text/css" href="/css/select2.min.css">
    <link rel="stylesheet" type="text/css" href="/css/table-filter.css?v=20270101-tf-5">
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: #1e1e1e; color: #d4d4d4; padding: 20px; min-height: 100vh; }}
        .page-header {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; padding-bottom: 15px; border-bottom: 1px solid #404040; }}
        .page-title {{ font-size: 24px; font-weight: 600; color: #76b900; }}
        .last-updated {{ font-size: 13px; color: #888; }}
        .dashboard-section {{ background: #2d2d2d; border-radius: 8px; margin-bottom: 20px; overflow: hidden; }}
        .section-header {{ padding: 12px 16px; background: #333; font-weight: 600; font-size: 14px; color: #76b900; display: flex; align-items: center; gap: 10px; border-bottom: 1px solid #404040; }}
        .section-content {{ padding: 16px; }}
        .section-content-table {{ padding: 0; }}
        .summary-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 12px; }}
        .summary-card {{ background: #252526; padding: 15px; border-radius: 6px; border-left: 3px solid #76b900; cursor: pointer; transition: all 0.2s ease; }}
        .summary-card:hover {{ background: #2d2d2d; transform: translateY(-1px); }}
        .summary-card.active {{ background: #333; border-left-width: 5px; }}
        .card-excellent {{ border-left-color: #76b900; }}
        .card-warning {{ border-left-color: #ff9800; }}
        .card-critical {{ border-left-color: #f44336; }}
        .card-info {{ border-left-color: #4fc3f7; }}
        .metric {{ font-size: 22px; font-weight: bold; color: #d4d4d4; }}
        .metric-label {{ font-size: 12px; color: #888; margin-top: 4px; }}
        .log-excellent {{ color: #76b900; font-weight: bold; }}
        .log-good {{ color: #8bc34a; font-weight: bold; }}
        .log-warning {{ color: #ff9800; font-weight: bold; }}
        .log-critical {{ color: #f44336; font-weight: bold; }}
        .total-excellent {{ color: #76b900; font-weight: bold; }}
        .total-good {{ color: #8bc34a; font-weight: bold; }}
        .total-warning {{ color: #ff9800; font-weight: bold; }}
        .total-critical {{ color: #f44336; font-weight: bold; }}
        .log-table {{ width: 100%; border-collapse: collapse; font-size: 13px; table-layout: fixed; }}
        .log-table th, .log-table td {{ border: 1px solid #404040; padding: 10px 12px; text-align: left; word-wrap: break-word; }}
        .log-table th {{ background: #333; color: #76b900; font-weight: 600; font-size: 12px; }}
        .log-table tbody tr {{ background: #252526; }}
        .log-table tbody tr:hover {{ background: #2d2d2d; }}
        .sortable {{ cursor: pointer; user-select: none; padding-right: 20px; }}
        .sortable:hover {{ background: #3c3c3c; }}
        .sort-arrow {{ font-size: 10px; color: #666; margin-left: 5px; opacity: 0.5; }}
        .sort-arrow::before {{ content: '▲▼'; }}
        .sortable.asc .sort-arrow::before {{ content: '▲'; color: #76b900; opacity: 1; }}
        .sortable.desc .sort-arrow::before {{ content: '▼'; color: #76b900; opacity: 1; }}
        .sortable.asc .sort-arrow, .sortable.desc .sort-arrow {{ opacity: 1; }}
        .filter-info {{ text-align: center; padding: 10px 15px; margin: 15px 16px; background: rgba(118, 185, 0, 0.1); border: 1px solid rgba(118, 185, 0, 0.3); border-radius: 6px; color: #76b900; display: none; font-size: 13px; }}
        .filter-info button {{ margin-left: 10px; padding: 4px 10px; background: #76b900; color: #000; border: none; border-radius: 4px; cursor: pointer; font-size: 12px; }}
        .severity-count {{ display: inline-block; padding: 2px 8px; border-radius: 4px; font-weight: bold; cursor: pointer; transition: all 0.2s ease; min-width: 30px; text-align: center; font-size: 12px; }}
        .severity-count:hover {{ transform: scale(1.05); }}
        .severity-count.critical {{ background: rgba(244, 67, 54, 0.2); color: #f44336; border: 1px solid #f44336; }}
        .severity-count.warning {{ background: rgba(255, 152, 0, 0.2); color: #ff9800; border: 1px solid #ff9800; }}
        .severity-count.error {{ background: rgba(255, 152, 0, 0.2); color: #ff9800; border: 1px solid #ff9800; }}
        .severity-count.info {{ background: rgba(79, 195, 247, 0.2); color: #4fc3f7; border: 1px solid #4fc3f7; }}
        .severity-count.zero {{ background: #333; color: #666; border: 1px solid #555; cursor: default; }}
        .log-details {{ display: none; background: #252526; border: 1px solid #404040; border-radius: 6px; margin: 10px 0; max-height: 400px; overflow-y: auto; }}
        .log-entry {{ padding: 10px 15px; border-bottom: 1px solid #404040; font-family: 'Courier New', monospace; font-size: 12px; color: #d4d4d4; }}
        .log-entry:last-child {{ border-bottom: none; }}
        .log-timestamp {{ color: #888; margin-right: 10px; }}
        .log-section {{ background: #3c3c3c; color: #d4d4d4; padding: 2px 6px; border-radius: 4px; font-size: 11px; margin-right: 10px; }}
        .log-repeats {{ background: #3a3320; color: #e5c07b; padding: 2px 6px; border-radius: 4px; font-size: 11px; margin-left: 10px; white-space: nowrap; }}
        .btn {{ padding: 8px 14px; border: none; border-radius: 4px; font-size: 13px; font-weight: 500; cursor: pointer; transition: all 0.2s; display: flex; align-items: center; gap: 6px; }}
        .btn-primary {{ background: linear-gradient(0deg, #76b900 0%, #5a8c00 100%); color: white; }}
        .btn-primary:hover {{ background: linear-gradient(0deg, #8bd400 0%, #6ba000 100%); }}
        .btn-secondary {{ background: linear-gradient(0deg, #4fc3f7 0%, #0288d1 100%); color: white; }}
        .btn-secondary:hover {{ background: linear-gradient(0deg, #81d4fa 0%, #039be5 100%); }}
        .action-buttons {{ display: flex; gap: 10px; align-items: center; }}
        .device-search-container {{ display: flex; align-items: center; gap: 8px; }}
        .device-search-container .select2-container {{ min-width: 200px; }}
        .device-search-container .select2-container--default .select2-selection--single {{ height: 34px; border: 1px solid #555; border-radius: 4px; background: #3c3c3c; display: flex; align-items: center; }}
        .device-search-container .select2-container--default .select2-selection--single .select2-selection__rendered {{ line-height: 34px; color: #d4d4d4; padding-left: 10px; font-size: 13px; }}
        .device-search-container .select2-container--default .select2-selection--single .select2-selection__arrow {{ height: 34px; }}
        .device-search-container .select2-container--default .select2-selection--single .select2-selection__placeholder {{ color: #888; }}
        .select2-dropdown {{ background: #2d2d2d; border: 1px solid #555; }}
        .select2-container--default .select2-search--dropdown .select2-search__field {{ background: #3c3c3c; border: 1px solid #555; color: #d4d4d4; }}
        .select2-container--default .select2-results__option {{ color: #d4d4d4; padding: 8px 12px; }}
        .select2-container--default .select2-results__option--highlighted[aria-selected] {{ background: #76b900; color: #000; }}
        .select2-container--default .select2-results__option[aria-selected=true] {{ background: #3c3c3c; }}
        .clear-search-btn {{ background: #f44336; color: white; border: none; padding: 6px 10px; border-radius: 4px; cursor: pointer; font-size: 12px; display: none; }}
        .clear-search-btn:hover {{ background: #d32f2f; }}
        ::-webkit-scrollbar {{ width: 8px; height: 8px; }}
        ::-webkit-scrollbar-track {{ background: #1e1e1e; }}
        ::-webkit-scrollbar-thumb {{ background: #404040; border-radius: 4px; }}
        ::-webkit-scrollbar-thumb:hover {{ background: #555; }}
        @keyframes spin {{ from {{ transform: rotate(0deg); }} to {{ transform: rotate(360deg); }} }}
        .coverage-banner {{ margin: 0 0 20px 0; padding: 9px 12px; background: #35270f; color: #ffb74d; border: 1px solid #6d511d; border-radius: 6px; font-size: 13px; }}
        .sample-note {{ margin: 0 0 20px 0; padding: 9px 12px; background: #252526; color: #9da5b4; border: 1px solid #3c3c3c; border-radius: 6px; font-size: 13px; }}
        .empty-row td {{ text-align: center; color: #888; padding: 30px; font-style: italic; }}
        .message-search {{ height: 34px; padding: 0 10px; background: #3c3c3c; border: 1px solid #555; border-radius: 4px; color: #d4d4d4; font-size: 13px; min-width: 200px; }}
        .message-search::placeholder {{ color: #888; }}
    </style>
</head>
<body data-analysis-summary="log"
      data-collection-status="{self.collection_status}"
      data-coverage-partial="{coverage_partial_attr}"
      data-coverage-expected="{len(coverage['expected_devices'])}"
      data-coverage-current="{len(coverage['current_devices'])}"
      data-coverage-partial-devices="{partial_devices_attr}">
    <div class="page-header">
        <div>
            <div class="page-title">Log Analysis Results</div>
            <div class="last-updated">Last Updated: {data_timestamp}</div>
        </div>
        <div class="action-buttons">
            <input id="messageSearch" class="message-search" type="text" placeholder="Search log text..." oninput="debouncedFilterByMessage()">
            <div class="device-search-container">
                <select id="deviceSearch" style="width: 200px;"><option value="">Search Device...</option></select>
                <button id="clearSearchBtn" class="clear-search-btn" onclick="clearDeviceSearch()">✕</button>
            </div>
            <button id="run-analysis" onclick="runAnalysis()" class="btn btn-secondary">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4Z"/></svg>
                Run Analysis
            </button>
            <button id="download-csv" onclick="downloadCSV()" class="btn btn-primary">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M14,2H6A2,2 0 0,0 4,4V20A2,2 0 0,0 6,22H18A2,2 0 0,0 20,20V8L14,2M18,20H6V4H13V9H18V20Z"/></svg>
                Download CSV
            </button>
        </div>
    </div>
    {coverage_banner}
    {sample_note}
    <div class="dashboard-section">
        <div class="section-header">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm1 15h-2v-6h2v6zm0-8h-2V7h2v2z"/></svg>
            Log Summary, last 3 hours
        </div>
        <div class="section-content">
            <div class="summary-grid">
                <div class="summary-card card-info" id="total-devices-card">
                    <div class="metric" id="total-devices">{total_devices}</div>
                    <div class="metric-label">Total Devices</div>
                </div>
                <div class="summary-card card-critical" id="critical-card">
                    <div class="metric log-critical" id="critical-logs">{totals['critical']}</div>
                    <div class="metric-label">Critical</div>
                </div>
                <div class="summary-card card-warning" id="warning-card">
                    <div class="metric log-warning" id="warning-logs">{totals['warning']}</div>
                    <div class="metric-label">Warning</div>
                </div>
                <div class="summary-card card-warning" id="error-card">
                    <div class="metric log-warning" id="error-logs">{totals['error']}</div>
                    <div class="metric-label">Error</div>
                </div>
                <div class="summary-card card-excellent" id="info-card">
                    <div class="metric log-good" id="info-logs">{totals['info']}</div>
                    <div class="metric-label">Info</div>
                </div>
            </div>
        </div>
    </div>
    
    <div class="dashboard-section">
        <div class="section-header">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M4,1H20A1,1 0 0,1 21,2V6A1,1 0 0,1 20,7H4A1,1 0 0,1 3,6V2A1,1 0 0,1 4,1M4,9H20A1,1 0 0,1 21,10V14A1,1 0 0,1 20,15H4A1,1 0 0,1 3,14V10A1,1 0 0,1 4,9M4,17H20A1,1 0 0,1 21,18V22A1,1 0 0,1 20,23H4A1,1 0 0,1 3,22V18A1,1 0 0,1 4,17Z"/></svg>
            Device Log Details
        </div>
        <div class="section-content-table">
            <div id="filter-info" class="filter-info">
                <span id="filter-text"></span>
                <button onclick="clearFilter()">Show All</button>
            </div>
            <table class="log-table" id="log-table">
                <thead>
                    <tr>
                        <th class="sortable" data-column="0" data-type="string">Device <span class="sort-arrow"></span></th>
                        <th class="sortable" data-column="1" data-type="number">Critical <span class="sort-arrow"></span></th>
                        <th class="sortable" data-column="2" data-type="number">Warning <span class="sort-arrow"></span></th>
                        <th class="sortable" data-column="3" data-type="number">Error <span class="sort-arrow"></span></th>
                        <th class="sortable" data-column="4" data-type="number">Info <span class="sort-arrow"></span></th>
                        <th class="sortable" data-column="5" data-type="number">Total <span class="sort-arrow"></span></th>
                    </tr>
                </thead>
                <tbody>"""
        
        # Sort devices by total log count (descending)
        sorted_devices = self._devices_worst_first()
        
        for device_name, counts in sorted_devices:
            total_count = sum(counts.values())
            device_label = html.escape(str(canonical(device_name)))
            device_attr = html.escape(str(device_name), quote=True)
            
            # Operational severity, not raw info volume, determines the row
            # color. A chatty but healthy device must not look critical.
            if counts['critical'] > 0:
                total_class = "total-critical"
            elif counts['error'] > 0 or counts['warning'] > 0:
                total_class = "total-warning"
            elif counts['info'] > 0:
                total_class = "total-good"
            else:
                total_class = "total-excellent"
            
            html_content += f"""
                    <tr data-device-key="{device_attr}">
                        <td>{device_label}</td>
                        <td>
                            <span class="severity-count critical {'zero' if counts['critical'] == 0 else ''}" 
                                  data-device="{device_attr}" data-severity="critical"
                                  id="critical-{device_attr}">
                                {counts['critical']}
                            </span>
                        </td>
                        <td>
                            <span class="severity-count warning {'zero' if counts['warning'] == 0 else ''}" 
                                  data-device="{device_attr}" data-severity="warning"
                                  id="warning-{device_attr}">
                                {counts['warning']}
                            </span>
                        </td>
                        <td>
                            <span class="severity-count error {'zero' if counts['error'] == 0 else ''}" 
                                  data-device="{device_attr}" data-severity="error"
                                  id="error-{device_attr}">
                                {counts['error']}
                            </span>
                        </td>
                        <td>
                            <span class="severity-count info {'zero' if counts['info'] == 0 else ''}" 
                                  data-device="{device_attr}" data-severity="info"
                                  id="info-{device_attr}">
                                {counts['info']}
                            </span>
                        </td>
                        <td><span class="{total_class}">{total_count}</span></td>
                    </tr>
                    <tr id="details-{device_attr}-critical" class="log-details" data-parent-device-key="{device_attr}">
                        <td colspan="6">
                            <div id="content-{device_attr}-critical"></div>
                        </td>
                    </tr>
                    <tr id="details-{device_attr}-warning" class="log-details" data-parent-device-key="{device_attr}">
                        <td colspan="6">
                            <div id="content-{device_attr}-warning"></div>
                        </td>
                    </tr>
                    <tr id="details-{device_attr}-error" class="log-details" data-parent-device-key="{device_attr}">
                        <td colspan="6">
                            <div id="content-{device_attr}-error"></div>
                        </td>
                    </tr>
                    <tr id="details-{device_attr}-info" class="log-details" data-parent-device-key="{device_attr}">
                        <td colspan="6">
                            <div id="content-{device_attr}-info"></div>
                        </td>
                    </tr>"""

        if not sorted_devices:
            if self.collection_status != "current" or coverage['partial']:
                empty_text = (
                    "No log data collected — collection is unavailable or "
                    "partial, not necessarily a healthy fabric."
                )
            else:
                empty_text = (
                    "No log entries were collected from any device in the "
                    "current run."
                )
            html_content += (
                '<tr class="empty-row"><td colspan="6">'
                + html.escape(empty_text)
                + '</td></tr>'
            )

        html_content += """
                </tbody>
            </table>
        </div>
    </div>
    
    <!-- jQuery and Select2 for device search -->
    <script src="/css/jquery-3.5.1.min.js"></script>
    <script src="/css/select2.min.js"></script>
    
    <script>
        // Log data embedded in the page
        const logData = """ + json_for_inline_script(dict(self.log_analysis)) + """;
        
        const AGE_LABELS = {
            recent: 'LAST 30 MIN',
            aging: '30 MIN - 2 H',
            historical: 'OVER 2 H',
            unknown: 'AGE UNKNOWN',
        };

        // Initialize page functionality
        let deviceSearchActive = false;
        let selectedDevice = '';
        let messageSearchActive = false;
        let messageText = '';       // what is searched for, in small letters
        let messageSearchDebounceTimer = null;
        const lineMatches = entry => String(entry.message || '').toLowerCase().includes(messageText);

        function resetMessageSearch() {
            // Also drop any pending debounced text-filter run: it would fire
            // after the caller applies its own card/device filter and stomp it.
            clearTimeout(messageSearchDebounceTimer);
            const input = document.getElementById('messageSearch');
            if (input) input.value = '';
            messageSearchActive = false;
            messageText = '';
        }
        
        document.addEventListener('DOMContentLoaded', function() {
            initSummaryCardFilters();
            initTableSorting();
            initLogDetailsClickHandlers();
            
            // Initialize device search
            populateDeviceList();
            initDeviceSearch();
        });
        
        function initLogDetailsClickHandlers() {
            // Event delegation for severity count clicks (survives table sorting)
            const table = document.getElementById('log-table');
            table.addEventListener('click', function(event) {
                if (event.target.classList.contains('severity-count') && !event.target.classList.contains('zero')) {
                    const deviceName = event.target.getAttribute('data-device');
                    const severity = event.target.getAttribute('data-severity');
                    if (deviceName && severity) {
                        toggleLogDetails(deviceName, severity);
                    }
                }
            });
        }
        
        function initSummaryCardFilters() {
            // Add click handlers to summary cards
            document.getElementById('total-devices-card').addEventListener('click', () => clearFilter());
            document.getElementById('critical-card').addEventListener('click', () => filterTable('critical'));
            document.getElementById('warning-card').addEventListener('click', () => filterTable('warning'));  
            document.getElementById('error-card').addEventListener('click', () => filterTable('error'));
            document.getElementById('info-card').addEventListener('click', () => filterTable('info'));
        }
        
        function filterTable(severity) {
            const table = document.querySelector('.log-table');
            const rows = table.querySelectorAll('tbody tr');
            const filterInfo = document.getElementById('filter-info');
            const filterText = document.getElementById('filter-text');

            resetMessageSearch();
            // Clear device search when using card filters
            if (deviceSearchActive) {
                selectedDevice = '';
                deviceSearchActive = false;
                $('#deviceSearch').val('').trigger('change');
                document.getElementById('clearSearchBtn').style.display = 'none';
            }
            
            // Remove active class from all cards
            document.querySelectorAll('.summary-card').forEach(card => card.classList.remove('active'));
            
            // Add active class to clicked card
            document.getElementById(severity + '-card').classList.add('active');
            
            let visibleCount = 0;
            
            // Filter table rows
            rows.forEach(row => {
                if (row.classList.contains('log-details')) {
                    row.style.display = 'none';
                    return;
                }
                
                const severityCell = getSeverityCellValue(row, severity);
                
                if (severityCell > 0) {
                    row.style.display = '';
                    if (!row.classList.contains('nfa-lifecycle-hidden') && !row.classList.contains('tf-hidden')) visibleCount++;
                } else {
                    row.style.display = 'none';
                }
            });
            
            // Show filter info
            const severityLabels = {
                'critical': 'Critical Issues',
                'warning': 'Warning Messages', 
                'error': 'Error Messages',
                'info': 'Info Messages'
            };
            
            filterText.textContent = `Showing ${visibleCount} devices with ${severityLabels[severity]}`;
            filterInfo.style.display = 'block';
        }
        
        function getSeverityCellValue(row, severity) {
            const severityMap = {
                'critical': 1, // Column index for Critical
                'warning': 2,  // Column index for Warning  
                'error': 3,    // Column index for Error
                'info': 4      // Column index for Info
            };
            
            const cellIndex = severityMap[severity];
            if (!cellIndex) return 0;
            
            const cell = row.cells[cellIndex];
            if (!cell) return 0;
            
            const countElement = cell.querySelector('.severity-count');
            if (!countElement) return 0;
            
            return parseInt(countElement.textContent) || 0;
        }
        
        function clearFilter() {
            const table = document.querySelector('.log-table');
            const allRows = table.querySelectorAll('tbody tr');
            const filterInfo = document.getElementById('filter-info');

            resetMessageSearch();
            // Also clear device search
            if (deviceSearchActive) {
                selectedDevice = '';
                deviceSearchActive = false;
                $('#deviceSearch').val('').trigger('change');
                document.getElementById('clearSearchBtn').style.display = 'none';
            }
            
            // Remove active class from all cards
            document.querySelectorAll('.summary-card').forEach(card => card.classList.remove('active'));
            
            // Add active class to total card
            document.getElementById('total-devices-card').classList.add('active');
            
            // Hide filter info
            filterInfo.style.display = 'none';
            
            // Show all rows (except detail rows)
            allRows.forEach(row => {
                if (row.classList.contains('log-details')) {
                    row.style.display = 'none';
                } else {
                    row.style.display = '';
                }
            });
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
            const table = document.querySelector('.log-table');
            const rows = table.querySelectorAll('tbody tr');
            const devices = new Map();  // data-device-key -> name in the first column
            
            rows.forEach(row => {
                if (!row.classList.contains('log-details') && !row.classList.contains('empty-row')) {
                    const deviceName = row.cells[0]?.textContent?.trim();
                    if (deviceName) devices.set(row.dataset.deviceKey, deviceName);
                }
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
            
            selectedDevice = deviceKey;
            deviceSearchActive = true;

            resetMessageSearch();
            // Clear card-based filter
            document.querySelectorAll('.summary-card').forEach(card => card.classList.remove('active'));
            
            const table = document.querySelector('.log-table');
            const rows = table.querySelectorAll('tbody tr');
            const filterInfo = document.getElementById('filter-info');
            const filterText = document.getElementById('filter-text');
            
            // Match on data-device-key so this keeps working when p2p-alias
            // rewrites the displayed device names.
            let matchCount = 0;
            let displayName = deviceKey;
            rows.forEach(row => {
                if (row.classList.contains('log-details')) {
                    row.style.display = 'none';
                    return;
                }
                
                if (row.dataset.deviceKey === deviceKey) {
                    if (matchCount === 0) displayName = row.cells[0]?.textContent?.trim() || deviceKey;
                    row.style.display = '';
                    matchCount++;
                } else {
                    row.style.display = 'none';
                }
            });
            
            // Show filter info
            filterText.textContent = 'Showing logs for device: ' + displayName;
            filterInfo.style.display = 'block';
            document.getElementById('clearSearchBtn').style.display = 'inline-block';
        }
        
        function clearDeviceSearch() {
            selectedDevice = '';
            deviceSearchActive = false;
            $('#deviceSearch').val('').trigger('change');
            document.getElementById('clearSearchBtn').style.display = 'none';
            
            const table = document.querySelector('.log-table');
            const allRows = table.querySelectorAll('tbody tr');
            const filterInfo = document.getElementById('filter-info');
            
            filterInfo.style.display = 'none';
            allRows.forEach(row => {
                if (row.classList.contains('log-details')) {
                    row.style.display = 'none';
                } else {
                    row.style.display = '';
                }
            });
        }

        // Free-text grep over collected log messages (all severities) — the
        // field operators most want to search across the fabric.
        function debouncedFilterByMessage() {
            clearTimeout(messageSearchDebounceTimer);
            // Re-read the input at fire time: a card/device filter click may
            // clear the field (resetMessageSearch) inside the debounce window
            // and a captured keystroke value would resurrect the old search.
            messageSearchDebounceTimer = setTimeout(() => {
                const input = document.getElementById('messageSearch');
                filterByMessage(input ? input.value : '');
            }, 200);
        }

        function filterByMessage(rawText) {
            const text = messageText = (rawText || '').trim().toLowerCase();
            const table = document.querySelector('.log-table');
            const rows = table.querySelectorAll('tbody tr');
            const filterInfo = document.getElementById('filter-info');
            const filterText = document.getElementById('filter-text');

            if (!text) {
                messageSearchActive = false;
                // Nothing to search: restore the full table (unless a device
                // search is active, which owns the view).
                if (!deviceSearchActive) {
                    document.querySelectorAll('.summary-card').forEach(card => card.classList.remove('active'));
                    document.getElementById('total-devices-card').classList.add('active');
                    filterInfo.style.display = 'none';
                    rows.forEach(row => {
                        row.style.display = row.classList.contains('log-details') ? 'none' : '';
                    });
                }
                return;
            }

            messageSearchActive = true;

            // Clear conflicting device/card filters.
            if (deviceSearchActive) {
                selectedDevice = '';
                deviceSearchActive = false;
                $('#deviceSearch').val('').trigger('change');
                document.getElementById('clearSearchBtn').style.display = 'none';
            }
            document.querySelectorAll('.summary-card').forEach(card => card.classList.remove('active'));

            let matchCount = 0;
            const found = [];       // the lines of the first ten switches are opened
            rows.forEach(row => {
                if (row.classList.contains('log-details')) {
                    row.style.display = 'none';
                    return;
                }
                const deviceKey = row.dataset.deviceKey;
                const severities = (deviceKey && logData[deviceKey]) || {};
                const matching = Object.keys(severities).filter(severity => (severities[severity] || []).some(lineMatches));
                row.style.display = matching.length ? '' : 'none';
                if (matching.length && !row.classList.contains('nfa-lifecycle-hidden') && !row.classList.contains('tf-hidden')) {
                    matchCount++;
                    if (matchCount <= 10) found.push(...matching.map(severity => [deviceKey, severity]));
                }
            });
            found.forEach(([deviceKey, severity]) => toggleLogDetails(deviceKey, severity));

            filterText.textContent = `Showing ${matchCount} device(s) with log text matching "${rawText.trim()}"${matchCount > 10 ? ', the lines of the first 10' : ''}`;
            filterInfo.style.display = 'block';
        }

        function toggleLogDetails(deviceName, severity) {
            const detailsRow = document.getElementById(`details-${deviceName}-${severity}`);
            const contentDiv = document.getElementById(`content-${deviceName}-${severity}`);
            
            // Check if elements exist (should always exist now)
            if (!detailsRow || !contentDiv) {
                return;
            }

            // Panels toggle independently so two severities (or two devices)
            // can be expanded side by side for comparison.
            if (detailsRow.style.display === 'table-row') {
                detailsRow.style.display = 'none';
                return;
            }
            
            // Check if logs exist for this severity
            const logs = logData[deviceName] && logData[deviceName][severity];
            if (!logs || logs.length === 0) {
                return; // Don't show anything for zero counts
            }
            
            // Log fields are untrusted text. Build their DOM nodes explicitly
            // so markup in a device log can never become executable HTML.
            if (!contentDiv.hasChildNodes()) {
                const fragment = document.createDocumentFragment();
                logs.forEach(log => {
                    const entry = document.createElement('div');
                    entry.className = 'log-entry';

                    if (log.timestamp) {
                        const timestamp = document.createElement('span');
                        timestamp.className = 'log-timestamp';
                        timestamp.textContent = String(log.timestamp);
                        entry.appendChild(timestamp);
                    }

                    const section = document.createElement('span');
                    section.className = 'log-section';
                    section.textContent = String(log.section ?? '');
                    entry.appendChild(section);

                    const severityTrace = document.createElement('span');
                    severityTrace.className = 'log-section';
                    severityTrace.textContent = String(log.severity ?? severity).toUpperCase();
                    entry.appendChild(severityTrace);

                    // Age is shown, not applied: severity reflects the event,
                    // this says how long ago it happened.
                    const ageBadge = document.createElement('span');
                    ageBadge.className = 'log-section';
                    ageBadge.textContent = AGE_LABELS[String(log.age ?? 'unknown')] || AGE_LABELS.unknown;
                    entry.appendChild(ageBadge);

                    const message = document.createElement('span');
                    message.className = 'log-message';
                    message.textContent = String(log.message ?? '');
                    entry.appendChild(message);

                    // A line that came again and again is in the sample a
                    // few times; its newest one says how many more there were.
                    const repeats = Number(log.repeats) || 0;
                    if (repeats > 0) {
                        const more = document.createElement('span');
                        more.className = 'log-repeats';
                        more.textContent = `+${repeats.toLocaleString('en-US')} more like this`;
                        more.title = 'Lines of this window that differ from this one only in their numbers. They are counted and left out of the sample.';
                        entry.appendChild(more);
                    }
                    fragment.appendChild(entry);
                });
                const others = document.createElement('div');
                others.className = 'log-repeats';
                fragment.appendChild(others);
                contentDiv.replaceChildren(fragment);
            }

            // With a text search only the lines that have it
            const without = logs.filter((log, index) => {
                const other = !lineMatches(log);
                contentDiv.children[index].style.display = other ? 'none' : '';
                return other;
            }).length;
            const others = contentDiv.children[logs.length];
            others.textContent = without ? `${without} more without "${messageText}"` : '';
            others.style.display = without ? '' : 'none';
            
            detailsRow.style.display = 'table-row';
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
                    sortLogTable(column, tableSortState.direction, type);
                });
            });
        }
        
        function sortLogTable(columnIndex, direction, type) {
            const table = document.getElementById('log-table');
            const tbody = table.querySelector('tbody');
            const rows = Array.from(tbody.rows).filter(row => !row.classList.contains('log-details') && !row.classList.contains('empty-row'));
            
            rows.sort((a, b) => {
                let aVal, bVal;
                
                if (type === 'number' && columnIndex > 0) {
                    // For severity count columns, try to get number from span first, then fallback to direct text
                    const aSpan = a.cells[columnIndex].querySelector('.severity-count');
                    const bSpan = b.cells[columnIndex].querySelector('.severity-count');
                    
                    if (aSpan && bSpan) {
                        // Severity columns with spans
                        aVal = parseInt(aSpan.textContent) || 0;
                        bVal = parseInt(bSpan.textContent) || 0;
                    } else {
                        // Total column (direct text content)
                        aVal = parseInt(a.cells[columnIndex].textContent.trim()) || 0;
                        bVal = parseInt(b.cells[columnIndex].textContent.trim()) || 0;
                    }
                } else {
                    // For device names and other text
                    aVal = a.cells[columnIndex].textContent.trim();
                    bVal = b.cells[columnIndex].textContent.trim();
                }
                
                let result = 0;
                
                switch(type) {
                    case 'number':
                        result = aVal - bVal;
                        break;
                    case 'string':
                    default:
                        result = aVal.localeCompare(bVal, undefined, { numeric: true, sensitivity: 'base' });
                        break;
                }
                
                return direction === 'desc' ? -result : result;
            });
            
            // DIFFERENT APPROACH: Move existing DOM nodes instead of destroying them
            rows.forEach(row => {
                const deviceKey = row.dataset.deviceKey;
                
                // Move the device row to its new position
                tbody.appendChild(row);
                
                // Move the associated log-details rows right after the device row
                const logDetailsRows = Array.from(tbody.querySelectorAll('.log-details')).filter(
                    detailRow => detailRow.dataset.parentDeviceKey === deviceKey
                );
                logDetailsRows.forEach(detailRow => tbody.appendChild(detailRow));
            });
        }
        
        // reattachClickHandlers function removed - no longer needed since we don't destroy DOM nodes
        
        // Run Analysis Function
        async function runAnalysis() {
            const button = document.getElementById('run-analysis');
            const originalText = button.innerHTML;
            let notification = null;

            const restoreButton = () => {
                button.disabled = false;
                button.innerHTML = originalText;
            };
            
            // Disable button and show loading
            button.disabled = true;
            button.innerHTML = `
                <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" style="animation: spin 1s linear infinite;">
                    <path d="M12,2A10,10 0 0,0 2,12A10,10 0 0,0 12,22A10,10 0 0,0 22,12A10,10 0 0,0 12,2M12,4A8,8 0 0,1 20,12A8,8 0 0,1 12,20A8,8 0 0,1 4,12A8,8 0 0,1 12,4M12,6A6,6 0 0,0 6,12A6,6 0 0,0 12,18A6,6 0 0,0 18,12A6,6 0 0,0 12,6M12,8A4,4 0 0,1 16,12A4,4 0 0,1 12,16A4,4 0 0,1 8,12A4,4 0 0,1 12,8Z"/>
                </svg>
                Running...
            `;
            
            try {
                const baseline = typeof window.nfaCaptureAnalysisState === 'function'
                    ? await window.nfaCaptureAnalysisState('logs')
                    : null;

                const response = await fetch('/trigger-monitor?scope=logs', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                    }
                });
                const data = await response.json();
                if (!response.ok || data.status !== 'success' || !data.trigger_id || data.scope !== 'logs') {
                    throw new Error(data.message || `HTTP ${response.status}`);
                }

                console.log('Monitor analysis triggered successfully');
                notification = document.createElement('div');
                    notification.style.cssText = `
                        position: fixed;
                        top: 20px;
                        right: 20px;
                        background: #c87f0a;
                        color: white;
                        padding: 15px 20px;
                        border-radius: 8px;
                        box-shadow: 0 4px 12px rgba(0,0,0,0.2);
                        z-index: 1000;
                        font-size: 14px;
                        max-width: 350px;
                        font-family: monospace;
                    `;
                const completionHelperAvailable =
                    typeof window.waitForNfaAnalysisCompletion === 'function';
                notification.innerHTML = `
                        <strong>Monitor Analysis Started</strong><br>
                        The logs analysis is running in the background.<br>
                        <small>${completionHelperAvailable
                            ? 'Page will refresh when the latest results are ready.'
                            : 'Page will automatically refresh in 35 seconds.'}</small>
                    `;
                document.body.appendChild(notification);

                if (!completionHelperAvailable) {
                    setTimeout(() => {
                        window.location.reload();
                    }, 35000);
                    return;
                }

                await window.waitForNfaAnalysisCompletion(
                    baseline, { scope: 'logs', pipelineId: data.trigger_id });
                window.location.reload();
            } catch (error) {
                console.error('❌ Analysis did not complete:', error);
                if (notification) notification.remove();
                restoreButton();
                alert(`Analysis did not complete: ${error.message || error}`);
            }
        }

        function csvEscape(value) {
            let text = String(value ?? '').replace(/\\r?\\n/g, ' ');
            // Prevent spreadsheet formula execution for untrusted log text.
            if (/^[=+\\-@\\t\\r]/.test(text)) text = "'" + text;
            return '"' + text.replace(/"/g, '""') + '"';
        }

        // CSV Download Function
        function downloadCSV() {
            try {
                // Get current date for filename
                const now = new Date();
                const dateStr = now.toLocaleDateString('sv-SE'); // YYYY-MM-DD, of the same clock as the time
                const timeStr = now.toTimeString().slice(0, 5).replace(':', '-'); // HH-MM
                const filename = `Log_Analysis_Report_${dateStr}_${timeStr}.csv`;
                
                // Create CSV header
                const headers = [
                    'Device',
                    'Critical',
                    'Warning',
                    'Error',
                    'Info',
                    'Total'
                ];
                
                let csvContent = '';
                
                // Get table data (only visible rows)
                const table = document.getElementById('log-table');
                const tbody = table.querySelector('tbody');
                const rows = tbody.querySelectorAll('tr');
                
                // Add summary stats as comments
                csvContent += `# Log Analysis Summary Report\\n`;
                csvContent += `# Generated: ${now.toLocaleString('sv-SE')}\\n`;
                csvContent += `# ${document.querySelector('.last-updated').textContent.trim()}\\n`;
                csvContent += `# Total Devices: ${document.getElementById('total-devices').textContent}\\n`;
                csvContent += `# Critical Issues: ${document.getElementById('critical-logs').textContent}\\n`;
                csvContent += `# Warning Messages: ${document.getElementById('warning-logs').textContent}\\n`;
                csvContent += `# Error Messages: ${document.getElementById('error-logs').textContent}\\n`;
                csvContent += `# Info Messages: ${document.getElementById('info-logs').textContent}\\n`;
                if (messageText) csvContent += `# Only the lines with: ${messageText}\\n`;
                csvContent += `#\\n`;
                csvContent += headers.map(csvEscape).join(',') + '\\n';

                const visibleDevices = [];
                
                // Process each visible row (skip log-details rows).
                // table-filter.js funnels hide rows via the tf-hidden class, never via
                // style.display; the export must honor both so it matches the visible table.
                rows.forEach(row => {
                    if (row.style.display !== 'none' &&
                        !row.classList.contains('tf-hidden') &&
                        !row.classList.contains('log-details')) {
                        const cells = row.querySelectorAll('td');
                        if (cells.length >= 6) {
                            visibleDevices.push({
                                key: row.dataset.deviceKey,
                                label: cells[0].textContent.trim()
                            });
                            const rowData = [
                                cells[0].textContent.trim(), // Device
                                cells[1].querySelector('.severity-count') ? cells[1].querySelector('.severity-count').textContent.trim() : '0', // Critical
                                cells[2].querySelector('.severity-count') ? cells[2].querySelector('.severity-count').textContent.trim() : '0', // Warning
                                cells[3].querySelector('.severity-count') ? cells[3].querySelector('.severity-count').textContent.trim() : '0', // Error
                                cells[4].querySelector('.severity-count') ? cells[4].querySelector('.severity-count').textContent.trim() : '0', // Info
                                cells[5].textContent.trim()  // Total
                            ];
                            
                            csvContent += rowData.map(csvEscape).join(',') + '\\n';
                        }
                    }
                });

                // Preserve event-level provenance: severity and age are
                // independent, so both are exported.
                csvContent += '\\n' + [
                    'Device',
                    'Severity',
                    'Age',
                    'Timestamp',
                    'Section',
                    'Message'
                ].map(csvEscape).join(',') + '\\n';
                visibleDevices.forEach(device => {
                    ['critical', 'error', 'warning', 'info'].forEach(severity => {
                        const entries = logData[device.key]?.[severity] || [];
                        entries.filter(lineMatches).forEach(entry => {
                            csvContent += [
                                device.label,
                                entry.severity || severity,
                                entry.age || 'unknown',
                                entry.timestamp || '',
                                entry.section || '',
                                entry.message || ''
                            ].map(csvEscape).join(',') + '\\n';
                        });
                    });
                });
                
                // Create and trigger download
                const blob = nfaCSV(csvContent);
                const link = document.createElement('a');
                const objectUrl = URL.createObjectURL(blob);
                link.href = objectUrl;
                link.download = filename;
                link.style.display = 'none';
                document.body.appendChild(link);
                link.click();
                document.body.removeChild(link);
                URL.revokeObjectURL(objectUrl);
                
                console.log(`CSV downloaded: ${filename}`);
                
            } catch (error) {
                console.error('❌ Error generating CSV:', error);
                alert('Error generating CSV file. Please try again.');
            }
        }
    </script>
    <script src="/css/local-time.js?v=20261226-2"></script>
    <script src="/p2p-alias.js"></script>
    <script src="/css/table-filter.js?v=20270101-tf-10"></script>
    <script src="/css/csv-file.js?v=20261229-1"></script>
    <script src="/css/map-link.js?v=20261225-1"></script>
    <script src="/css/analysis-guard.js?v=20260731-analysis-3"></script>
</body>
</html>"""
        
        # Write HTML file
        output_file = os.path.join(self.data_dir, "log-analysis.html")
        _atomic_write(output_file, html_content)

        print(f"Log analysis HTML generated: {output_file}")
    
    def _newest_entries(self, device_name, entries, limit):
        """The ``limit`` entries of a device that were logged last, oldest
        first. The sections of a collection overlap, one of them lists its
        lines newest first, and a line is kept where it is read first: the
        end of the list was the oldest hour of the widest section, not the
        newest lines. A line whose time cannot be read stays ahead of the
        dated ones, in the order it was read."""
        clock = self.device_clocks.get(device_name)

        def logged_at(entry):
            text = entry.get('message', '') if isinstance(entry, dict) else str(entry)
            parsed = self.parse_timestamp_to_datetime(text, clock)
            return parsed.timestamp() if parsed else float('-inf')

        return sorted(entries, key=logged_at)[-limit:]

    def _newest_of_each_kind(self, device_name, entries, limit):
        """The same, and the newest of each kind beside them: twenty links that
        went down at once say last what happened, and hide why. Not in place of
        one of them: when that kind had left the last hours, an older line came
        back into the report, and was told as a new one."""
        entries = self._newest_entries(device_name, entries, len(entries)) if entries else []
        newest = {re.sub(r"[\d.:]+", "#", entry.get('message', '') if isinstance(entry, dict) else str(entry)): number
                  for number, entry in enumerate(entries)}
        chosen = {*sorted(newest.values())[-limit:], *range(len(entries))[-limit:]}
        return [entries[number] for number in sorted(chosen)]

    def clocks_off(self):
        """Seconds to add to the time of a switch whose clock is wrong.

        Every scan measures them a little differently. The value of the scan
        before stays then, or the Timeline would have each line twice.
        """
        try:
            with open(os.path.join(self.data_dir, "log_summary.json"), encoding="utf-8") as handle:
                before = json.load(handle)["clock_off"]
            before = dict(before)
        except (OSError, ValueError, KeyError, TypeError):
            before = {}
        off = {}
        for device, clock in self.device_clocks.items():
            seconds = round(self.arrived[device] - clock.timestamp())
            # The switch says its time before it reads its logs. A slow one
            # needs minutes for the rest, and seems to be behind by them.
            # At one of these limits, what the scan before said holds on.
            last = before.get(device)
            if seconds < -120 or seconds > 600 or isinstance(last, int) and abs(last - seconds) <= 60:
                off[device] = last if isinstance(last, int) and abs(last - seconds) <= 600 else seconds
        return off

    # Words of NVUE before a secret that are a part of an address in a request, and keys in its body
    _NVUE_SECRETS = r"(?:read(?:only|write)-community(?:-v6)?|community-password|auth-(?:md5|sha)|encrypt-(?:aes|des))"
    _SECRETS_OF_A_LINE = (
        # ".../readonly-community/NAME" in the requests that NVUE writes down before Cumulus Linux 5.19
        (r"(?i)((?:/|%2F)" + _NVUE_SECRETS + r"(?:/|%2F))(?:(?!%2F|%22)[^/?\s\"])+", r"\1[hidden]"),
        # As a setting: api_key=NAME, {"password": "NAME"}, "readonly-community": {"NAME": ...
        (r"(?i)((?:" + _NVUE_SECRETS + r"|password|passwd(?!:)|passphrase|secret|token|api[-_]?key|md5-key|snmp[-_]community|psk|private[-_]key|pass(?==))\\?[\"']?\s*[:=]\s*)"
         r"(?:\{.*|\\\".*?(?:\\\"|$)|\"(?:\\.|[^\"\\])*\"?|'[^']*'?|[^\s\"',;&}]+)", r"\1[hidden]"),
        # Commands of FRR, and the hash of a password
        (r"(\b(?:neighbor \S+ password|authentication-key|message-digest-key \S+ md5)\s).*", r"\1[hidden]"),
        (r"\$\w{1,8}\$[^\s\"']+", "[hidden]"),
        # sshd names everybody who is not known, and now and then somebody types the password there
        (r"(\b(?:[Ii]nvalid|illegal) user ).*?(?=(?: from)? \S+ port \d| from \S+$|$)", r"\1[hidden]"),
        (r"(?i)(\bauthorization[\"']?\s*[:=]\s*[\"']?(?:(?:bearer|basic|token)\s+)?)[^\s\"',;}]+", r"\1[hidden]"),
        # Of most programs nobody knows which word is one: "snmpwalk -c NAME", "curl -u NAME:PASSWORD"
        (r"(\bENV=).*?(?= ; COMMAND=|$)", r"\1[hidden]"),
        (r"(\bCOMMAND=(?!\S*/(?:nv|systemctl)\s)\S+)\s.*", r"\1 [hidden]"),
        (r"\bnv\s.*", lambda command: export_artifacts.without_secrets(command[0])),
    )

    @classmethod
    def _without_secrets(cls, message):
        """A switch writes down the commands that somebody gives it, and the export needs no login"""
        message = export_artifacts.without_credentials(message or "")
        for what, instead in cls._SECRETS_OF_A_LINE:
            message = re.sub(what, instead, message)
        return message

    # A line that keeps coming has so many rows on the Timeline in a day, and then at most one in an hour
    ROWS_OF_A_LINE = 6
    KEEPS_COMING = " (keeps coming, at most one row an hour)"

    def _rows_for_the_timeline(self, events):
        """The events without the rows that say what stands there already.

        A switch whose neighbor is shut writes the same error every ten seconds, and
        every scan brought three more rows of it. The Timeline keeps 2,000 of a kind:
        within days those of all the other switches were gone. And a line that left
        the section of its daemon came again under the name of the next one.
        """
        try:
            with open(os.path.join(self.data_dir, analysis_events.EVENTS_SUBDIR, "log.json"), encoding="utf-8") as handle:
                stored = [(event, int(event["ts"])) for event in json.load(handle)["events"]]
        except (OSError, ValueError, KeyError, TypeError):
            stored = []
        room = analysis_events.DETAIL_MAX_LEN - len(self.KEEPS_COMING)

        def line_of(event):
            text = re.sub(r'^(?:\d{4}-\d{2}-\d{2}[T ]\S+|\w{3}\s+\d+\s+[\d:]+)\s+\S+\s+', '',
                          str(event["detail"]).strip().removesuffix(self.KEEPS_COMING)[:room])
            # The number of a part is none that changes: the second supply is another fault than the first one
            parts = re.findall(r'(?i)\b(?:(?:psu|fan|slot|bay|lane|sensor|core|unit|disk|port)s?[ :#=/-]*\d{1,3}|(?:vlan|vni|vrf)[ :#=/-]*\d+)\b', text)
            return event["device"], event["kind"], self._repeat_key(text), *(part.lower() for part in parts)

        told = defaultdict(list)
        for event, at in stored:
            told[line_of(event)].append(at)
        rows = []
        for event in sorted(events, key=lambda event: event["ts"]):
            at, times = event["ts"], told[line_of(event)]
            if at in times:
                continue
            day = [then for then in times if at - 86400 < then < at]
            if len(day) >= self.ROWS_OF_A_LINE:
                if at - max(day) < 3600:
                    continue
                event = {**event, "detail": event["detail"].strip()[:room] + self.KEEPS_COMING}
            times.append(at)
            rows.append(event)
        return rows

    def save_summary_data(self):
        """Save summary data for dashboard and AI integration"""
        clock_off = self.clocks_off()
        coverage = self.coverage_summary()
        unsupported_sources = coverage.pop('unsupported_sources')
        recent_messages, recent_at = {}, {}
        for device, categories in self.log_analysis.items():
            msgs = []
            for severity, limit in (("critical", 20), ("error", 10), ("warning", 5)):
                for entry in self._newest_of_each_kind(device, categories.get(severity, []), limit):
                    text = entry.get('message', str(entry)) if isinstance(entry, dict) else str(entry)
                    # These go to Slack and to the AI
                    msgs.append(f"[{severity.upper()}] {self._without_secrets(text)[:200]}")
                    at = self.parse_timestamp_to_datetime(text, self.device_clocks.get(device))
                    recent_at.setdefault(device, []).append(round(at.timestamp()) + clock_off.get(device, 0) if at else 0)
            if msgs:
                recent_messages[device] = msgs
        
        totals = {severity: sum(device[severity] for device in self.log_counts.values())
                  for severity in ("critical", "warning", "error", "info")}
        # The bonds that lost a link and that _raise_lost_rack() left where they were: every server that restarts writes
        # these lines. They stand on the page, and no message goes out for them alone
        everyday = {device: {severity: sum(bool(LOST_BY_A_BOND.search(row['message'])) for row in categories.get(severity, []) if isinstance(row, dict))
                             for severity in ("warning", "error")} for device, categories in self.log_analysis.items()}
        shared = self.shared_lines()
        generated_at = datetime.now(timezone.utc)
        summary_data = {
            "timestamp": generated_at.isoformat(),
            "collection_status": self.collection_status,
            "coverage": coverage,
            "source_status": {
                device: dict(sorted(statuses.items()))
                for device, statuses in sorted(self.source_status.items())
            },
            "unsupported_sources": unsupported_sources,
            "left_out": self.left_out_summary(),
            # Lines a device wrote that are not in its sample because a line
            # of the sample stands for them; "device_counts" counts the lines
            # of the sample.
            "device_repeats": self.device_repeats(),
            "total_devices": len(self.log_counts),
            "totals": totals,
            # For the open issues: a line that many switches wrote is one of them
            "issues": {severity: totals[severity] + sum(1 - sum(devices.values()) for level, _text, devices in shared if level == severity)
                       for severity in ("critical", "warning", "error")},
            "shared_lines": [{"severity": severity, "devices": len(devices), "message": text[:200]}
                             for severity, text, devices in shared[:20]],
            # And who wrote a line beside those
            "other_writers": {severity: [device for device, categories in sorted(self.log_analysis.items())
                                         if len(categories.get(severity, [])) > sum(
                                             devices.get(device, 0) for level, _text, devices in shared if level == severity)][:500]
                              for severity in ("critical", "error", "warning")},
            "device_counts": dict(self.log_counts),
            "everyday": {device: counts for device, counts in everyday.items() if any(counts.values())},
            "clock_off": clock_off,
            "recent_messages": recent_messages,
            "recent_at": recent_at      # when each of them was written, by the clock of this server
        }
        
        summary_file = os.path.join(self.data_dir, "log_summary.json")
        _atomic_write(summary_file, json.dumps(summary_data, indent=2))

        # Public machine-readable export: same log entries the HTML report
        # embeds, in display order (devices with the worst lines first,
        # severities critical -> error -> warning -> info), with the same
        # headline totals as log_summary.json. I/O errors must propagate so
        # the monitor transaction rolls back.
        sorted_devices = self._devices_worst_first()
        export_rows = []
        for device_name, _counts in sorted_devices:
            categories = self.log_analysis.get(device_name, {})
            for severity in ("critical", "error", "warning", "info"):
                for entry in categories.get(severity, []):
                    if not isinstance(entry, dict):
                        continue
                    export_rows.append({
                        "device": str(canonical(device_name)),
                        "severity": entry.get("severity", severity),
                        "age": entry.get("age", "unknown"),
                        "timestamp": entry.get("timestamp"),
                        "section": entry.get("section"),
                        "message": self._without_secrets(entry.get("message")),
                        "repeats": entry.get("repeats", 0),
                    })
        export_artifacts.write_export(
            self.data_dir,
            "log",
            export_rows,
            {**summary_data["totals"],
             "total_devices": summary_data["total_devices"]},
            # As in the exports of the other analyses: a switch that did not answer is missing here
            "partial" if summary_data["collection_status"] == "current" and coverage["partial"] else summary_data["collection_status"],
            generated_at=generated_at.timestamp(),
        )

        # Timeline sidecar (best-effort; publish_events never raises). Only
        # unambiguous ISO-stamped lines are emitted — syslog month/day stamps
        # have no year/timezone and would misplace events on the timeline.
        timeline_events = []
        for device_name, categories in self.log_analysis.items():
            for severity, mapped in (("critical", "critical"),
                                     ("error", "warning")):
                for entry in categories.get(severity, []):
                    if not isinstance(entry, dict):
                        continue
                    stamp = self.parse_timestamp_to_datetime(
                        str(entry.get("message") or ""),
                        self.device_clocks.get(device_name))
                    if stamp is None:
                        continue
                    timeline_events.append({
                        "ts": int(stamp.timestamp()) + clock_off.get(device_name, 0),
                        "severity": mapped,
                        "device": str(canonical(device_name)),
                        "object": str(entry.get("section") or "log"),
                        "kind": "log-%s" % severity,
                        "detail": str(entry.get("message") or ""),
                    })
        analysis_events.publish_events(self.data_dir, "log", self._rows_for_the_timeline(timeline_events))

        print(f"Log summary data saved: {summary_file}")
    
    def run_analysis(self):
        """Main analysis function"""
        print("Starting log analysis...")
        
        if not os.path.exists(self.log_data_dir):
            print(f"❌ Log data directory not found: {self.log_data_dir}")
            return False
        
        # Process all log files
        asset_snapshot = read_asset_snapshot()
        statuses, _asset_mtime, assets_available = asset_snapshot
        snapshot_valid = asset_snapshot_is_valid(asset_snapshot)
        if assets_available and not snapshot_valid:
            print("❌ Asset snapshot is invalid or incomplete")
            return False
        inventory_hosts = set(statuses) if snapshot_valid else set()
        try:
            collection_outcomes = read_collection_outcomes()
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"❌ Collection outcome manifest is invalid: {exc}")
            return False
        expected_current_hosts = (
            {
                host for host, status in collection_outcomes.items()
                if status == "current"
            }
            if collection_outcomes is not None else
            (
                {host for host, status in statuses.items() if status == "OK"}
                if snapshot_valid else set()
            )
        )
        all_devices_unavailable = snapshot_valid and not expected_current_hosts
        log_files = [
            f for f in os.listdir(self.log_data_dir)
            if f.endswith('_logs.txt')
            and is_current_collection(
                os.path.join(self.log_data_dir, f),
                f.removesuffix('_logs.txt'),
                asset_snapshot,
            )
        ]
        
        collected_hosts = {
            filename.removesuffix('_logs.txt') for filename in log_files
        }
        self.expected_devices = set(
            collection_outcomes
            if collection_outcomes is not None
            else (inventory_hosts or collected_hosts)
        )
        self.current_devices = set(collected_hosts)
        missing_hosts = sorted(expected_current_hosts - collected_hosts)
        if missing_hosts:
            print(
                "⚠ Missing current log collections; publishing partial coverage for: "
                + ", ".join(missing_hosts)
            )
        if not log_files and not all_devices_unavailable:
            print("⚠️  No log files found")
            return False
        if all_devices_unavailable:
            self.collection_status = "unavailable"
        
        sample_mtimes = []
        failed_devices = []
        for log_file in log_files:
            device_name = log_file.replace('_logs.txt', '')
            log_file_path = os.path.join(self.log_data_dir, log_file)
            try:
                sample_mtimes.append(os.path.getmtime(log_file_path))
            except OSError:
                pass

            # Ensure device is initialized in counts (even if no logs)
            if device_name not in self.log_counts:
                self.log_counts[device_name] = {"critical": 0, "warning": 0, "error": 0, "info": 0}
                self.log_analysis[device_name] = {"critical": [], "warning": [], "error": [], "info": []}

            if not self.process_device_logs(device_name, log_file_path):
                failed_devices.append(device_name)

        self.newest_sample_mtime = max(sample_mtimes) if sample_mtimes else None

        if failed_devices:
            # A host-local read failure is a coverage gap, not a fabric-wide
            # analysis failure; publish partial coverage for the survivors.
            print(
                "❌ Failed to process current logs for: "
                + ", ".join(sorted(failed_devices))
            )
            self.current_devices -= set(failed_devices)
            # Drop failed devices from the counts so they are surfaced as a
            # coverage gap (partial banner) instead of rendering as healthy
            # all-zero rows that inflate Total Devices.
            for device_name in failed_devices:
                self.log_counts.pop(device_name, None)
                self.log_analysis.pop(device_name, None)
            if len(failed_devices) == len(log_files):
                return False

        print(f"Processed {len(log_files) - len(failed_devices)} devices")
        
        # Generate outputs
        self.generate_html_report()
        self.save_summary_data()
        if all_devices_unavailable:
            mark_html_collection_unavailable(
                os.path.join(self.data_dir, "log-analysis.html")
            )
        
        # Print summary
        total_logs = sum(sum(device.values()) for device in self.log_counts.values())
        total_critical = sum(device["critical"] for device in self.log_counts.values())
        total_warning = sum(device["warning"] for device in self.log_counts.values())
        
        print(f"Analysis complete:")
        print(f"   • Total devices: {len(self.log_counts)}")
        print(f"   • Total log entries: {total_logs}")
        print(f"   • Critical issues: {total_critical}")
        print(f"   • Warnings: {total_warning}")
        
        return True

def main():
    """Main entry point"""
    try:
        analyzer = LogAnalyzer()
        success = analyzer.run_analysis()
        return 0 if success else 1
    except Exception as e:
        print(f"❌ Log analysis failed: {e}")
        return 1

if __name__ == "__main__":
    exit(main())
