#!/bin/bash
# provision-api.sh - Provision API (ZTP + Base Config)
# Backend for provision.html
# Called by nginx fcgiwrap

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

# Upgrade workers are internal detached processes started by this CGI.  They do
# not emit HTTP and must not depend on a browser request remaining open.
UPGRADE_WORKER_MODE=false
UPGRADE_JOB_ID=""
DISCOVERY_WORKER_MODE=false
DISCOVERY_SCHEDULE_MODE=false
UPGRADE_RESUME_MODE=false
DISCOVERY_JOB_ID=""
DEPLOY_WORKER_MODE=false
DEPLOY_JOB_ID=""
case "${1:-}" in
    --upgrade-worker)
        [[ "${2:-}" =~ ^[a-f0-9-]{36}$ ]] || exit 2
        UPGRADE_WORKER_MODE=true
        UPGRADE_JOB_ID="$2"
        ;;
    --discovery-worker)
        [[ "${2:-}" =~ ^[a-f0-9-]{36}$ ]] || exit 2
        DISCOVERY_WORKER_MODE=true
        DISCOVERY_JOB_ID="$2"
        ;;
    --deploy-worker)
        [[ "${2:-}" =~ ^[a-f0-9-]{36}$ ]] || exit 2
        DEPLOY_WORKER_MODE=true
        DEPLOY_JOB_ID="$2"
        ;;
    --discovery-schedule)
        DISCOVERY_SCHEDULE_MODE=true
        ;;
    --upgrade-resume)
        UPGRADE_RESUME_MODE=true
        ;;
    *)
        # Admin-only guard (validates session, exits 401/403 if not admin)
        source "$(dirname "$0")/auth-guard.sh"
        require_admin
        ;;
esac

# Load allowlisted config data through the fixed, root-owned parser.
if [[ -x /usr/local/bin/nfa-config ]]; then
    eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
fi

# FastCGI request environments need not retain the container's startup
# variables. Recover only the root-owned Docker DHCP fields used by this API.
DOCKER_DHCP_GUARD=/usr/local/libexec/nfa-dhcpd-guard
DOCKER_DHCP_RUNTIME_STATE=/run/nfa/docker-dhcp-runtime.env
if [[ -x "$DOCKER_DHCP_GUARD" && -r "$DOCKER_DHCP_RUNTIME_STATE" ]]; then
    # shellcheck disable=SC1090
    source "$DOCKER_DHCP_RUNTIME_STATE"
    NFA_DHCP_MODE="${DHCP_RUNTIME_MODE:-disabled}"
    DHCP_INTERFACE="${DHCP_RUNTIME_INTERFACE:-}"
    PROVISION_SERVER_IP="${DHCP_RUNTIME_SERVER_IP:-}"
fi

NFA_DIR="${NFA_DIR:-/home/nfa/nfa}"
NFA_USER="${NFA_USER:-nfa}"
WEB_ROOT="${WEB_ROOT:-/var/www/html}"

# DHCP config paths
DHCP_HOSTS_FILE="${DHCP_HOSTS_FILE:-/etc/dhcp/dhcpd.hosts}"
DHCP_CONF_FILE="${DHCP_CONF_FILE:-/etc/dhcp/dhcpd.conf}"
DHCP_LEASES_FILE="${DHCP_LEASES_FILE:-/var/lib/dhcp/dhcpd.leases}"
DHCP_LOG_FILE="${DHCP_LOG_FILE:-/var/log/nfa/dhcpd.log}"
ZTP_SCRIPT_FILE="${ZTP_SCRIPT_FILE:-${WEB_ROOT}/cumulus-ztp.sh}"
BASE_CONFIG_DIR="${BASE_CONFIG_DIR:-${NFA_DIR}/sw-base}"
PROVISION_UPLOAD_DIR="${PROVISION_UPLOAD_DIR:-${WEB_ROOT}/provision-uploads}"

POST_DATA=""
POST_DATA_FILE=""
LINES_PARAM=""
PROVISION_UPLOAD_FD=""
if [[ "$UPGRADE_WORKER_MODE" == true ]]; then
    ACTION="upgrade-worker"
elif [[ "$DISCOVERY_WORKER_MODE" == true ]]; then
    ACTION="discovery-worker"
elif [[ "$DEPLOY_WORKER_MODE" == true ]]; then
    ACTION="deploy-worker"
elif [[ "$DISCOVERY_SCHEDULE_MODE" == true ]]; then
    ACTION="discovery-schedule"
elif [[ "$UPGRADE_RESUME_MODE" == true ]]; then
    ACTION="upgrade-resume"
else
    # Output JSON header
    echo "Content-Type: application/json"
    echo ""

    # Parse query string
    ACTION=$(echo "$QUERY_STRING" | grep -oP 'action=\K[^&]*' | head -1)
    LINES_PARAM=$(echo "$QUERY_STRING" | grep -oP '(^|&)lines=\K[0-9]+' | head -1)

    # Read POST data if present (multipart uploads use a preserved request-body FD)
    if [ "$REQUEST_METHOD" = "POST" ] && [ -n "$CONTENT_LENGTH" ] && [ "$CONTENT_LENGTH" -gt 0 ] 2>/dev/null; then
        # Preserve the original CGI request body before the Python heredoc
        # replaces stdin with the embedded source code.
        case "$CONTENT_TYPE" in
            multipart/form-data*) exec 3<&0; PROVISION_UPLOAD_FD=3 ;;
            *)
                if [ "$CONTENT_LENGTH" -gt 65536 ]; then
                    # Bodies this large overflow the kernel per-string env limit
                    # (MAX_ARG_STRLEN) on exec; spool them to a temp file instead.
                    POST_DATA_FILE=$(mktemp /tmp/nfa-provision-request.XXXXXX) || POST_DATA_FILE=""
                    if [ -n "$POST_DATA_FILE" ]; then
                        trap 'rm -f "$POST_DATA_FILE"' EXIT
                        head -c "$CONTENT_LENGTH" > "$POST_DATA_FILE"
                    fi
                else
                    POST_DATA=$(head -c "$CONTENT_LENGTH")
                fi
                ;;
        esac
    fi
fi

# Discovery config
DISCOVERY_RANGE="${DISCOVERY_RANGE:-}"
AUTO_BASE_CONFIG="${AUTO_BASE_CONFIG:-true}"
AUTO_ZTP_DISABLE="${AUTO_ZTP_DISABLE:-true}"
AUTO_SET_HOSTNAME="${AUTO_SET_HOSTNAME:-true}"

# Export for Python
export NFA_DIR NFA_USER WEB_ROOT
export DHCP_HOSTS_FILE DHCP_CONF_FILE DHCP_LEASES_FILE DHCP_LOG_FILE ZTP_SCRIPT_FILE BASE_CONFIG_DIR
export NFA_DHCP_MODE DHCP_INTERFACE PROVISION_SERVER_IP
export PROVISION_UPLOAD_DIR
export DISCOVERY_RANGE AUTO_BASE_CONFIG AUTO_ZTP_DISABLE AUTO_SET_HOSTNAME
export POST_DATA POST_DATA_FILE ACTION LINES_PARAM UPGRADE_JOB_ID UPGRADE_WORKER_MODE
export DISCOVERY_JOB_ID DISCOVERY_WORKER_MODE DISCOVERY_SCHEDULE_MODE UPGRADE_RESUME_MODE
export DEPLOY_JOB_ID DEPLOY_WORKER_MODE
export PROVISION_UPLOAD_FD
export PROVISION_API_SCRIPT="${BASH_SOURCE[0]}"

python3 << 'PYTHON_SCRIPT'
import json
import sys
import os
import re
import shlex
import subprocess
import fcntl
import stat
import tempfile
import uuid
import hashlib
import base64
import ipaddress
import io
import socket
import shutil
import pwd
import grp
from urllib.parse import urlparse
from contextlib import contextmanager, ExitStack
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import time

ACTION = os.environ.get('ACTION', '')
POST_DATA = os.environ.get('POST_DATA', '')
POST_DATA_FILE = os.environ.get('POST_DATA_FILE', '')
if not POST_DATA and POST_DATA_FILE:
    # Large request bodies are spooled to a temp file by the shell wrapper
    # because they exceed the kernel per-string environment limit on exec.
    try:
        with open(POST_DATA_FILE, 'r') as post_fh:
            POST_DATA = post_fh.read()
    except OSError:
        POST_DATA = ''
NFA_DIR = os.environ.get('NFA_DIR', '/home/nfa/nfa')
# Shared address handling is installed with the collector modules.
sys.path.insert(0, NFA_DIR)
NFA_USER = os.environ.get('NFA_USER', 'nfa')
WEB_ROOT = os.environ.get('WEB_ROOT', '/var/www/html')
DHCP_HOSTS_FILE = os.environ.get('DHCP_HOSTS_FILE', '/etc/dhcp/dhcpd.hosts')
DHCP_LEASES_FILE = os.environ.get('DHCP_LEASES_FILE', '/var/lib/dhcp/dhcpd.leases')
DHCP_LOG_FILE = os.environ.get('DHCP_LOG_FILE', '/var/log/nfa/dhcpd.log')
ISC_DHCP_DEFAULT_FILE = os.environ.get('ISC_DHCP_DEFAULT_FILE', '/etc/default/isc-dhcp-server')
DOCKER_DHCP_GUARD = '/usr/local/libexec/nfa-dhcpd-guard'
ZTP_SCRIPT_FILE = os.environ.get('ZTP_SCRIPT_FILE', f'{WEB_ROOT}/cumulus-ztp.sh')
BASE_CONFIG_DIR = os.environ.get('BASE_CONFIG_DIR', f'{NFA_DIR}/sw-base')
PROVISION_UPLOAD_DIR = os.environ.get('PROVISION_UPLOAD_DIR', f'{WEB_ROOT}/provision-uploads')
ZTP_ARTIFACTS_DIR = os.environ.get(
    'ZTP_ARTIFACTS_DIR', os.path.join(PROVISION_UPLOAD_DIR, 'ztp-artifacts')
)
ZTP_ARTIFACT_GRACE_SECONDS = 86400
DISCOVERY_RANGE = os.environ.get('DISCOVERY_RANGE', '')
AUTO_BASE_CONFIG = os.environ.get('AUTO_BASE_CONFIG', 'true') == 'true'
AUTO_ZTP_DISABLE = os.environ.get('AUTO_ZTP_DISABLE', 'true') == 'true'
AUTO_SET_HOSTNAME = os.environ.get('AUTO_SET_HOSTNAME', 'true') == 'true'
DISCOVERY_CACHE_FILE = f'{WEB_ROOT}/discovery-cache.json'
INVENTORY_FILE = f'{WEB_ROOT}/inventory.json'
SERIAL_MAPPING_FILE = f'{WEB_ROOT}/serial-mapping.txt'
GENERATED_CONFIGS_DIR = f'{WEB_ROOT}/generated_config_folder'
UPGRADE_JOBS_DIR = '/var/lib/nfa/upgrade-jobs'
UPGRADE_JOB_SCHEMA_VERSION = 2
UPGRADE_JOB_ID_PATTERN = (
    r'[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}'
)
DISCOVERY_JOBS_DIR = '/var/lib/nfa/provision-jobs'
UPGRADE_JOB_ID = os.environ.get('UPGRADE_JOB_ID', '')
DISCOVERY_JOB_ID = os.environ.get('DISCOVERY_JOB_ID', '')
DEPLOY_JOB_ID = os.environ.get('DEPLOY_JOB_ID', '')
PROVISION_API_SCRIPT = os.path.abspath(os.environ.get('PROVISION_API_SCRIPT', 'provision-api.sh'))
INVENTORY_LOCK_FILE = f'{WEB_ROOT}/.inventory.lock'
PROVISION_TRANSACTION_FILE = os.environ.get(
    'NFA_PROVISION_TRANSACTION_FILE',
    os.path.join(DISCOVERY_JOBS_DIR, '.config-transaction.json'),
)
DHCP_OPERATION_LOCK_FILE = os.environ.get(
    'NFA_DHCP_OPERATION_LOCK_FILE', f'{WEB_ROOT}/.dhcp-operation.lock'
)
# The validation candidates are staged beside the live DHCP configuration (see
# validate_dhcp_config_candidate) and /etc/dhcp is root-owned, so www-data
# reaches them through sudo. Their names are therefore fixed: sudoers can name
# a fixed path exactly, while a PID-derived one would need a wildcard grant.
# install.sh lists both paths beside its other tee entries; renaming either
# here without renaming it there breaks every save that validates DHCP.
DHCP_VALIDATION_CONF_NAME = '.nfa-validate.conf'
DHCP_VALIDATION_HOSTS_NAME = '.nfa-validate.hosts'
DHCP_VALIDATION_LOCK_FILE = os.environ.get(
    'NFA_DHCP_VALIDATION_LOCK_FILE', f'{WEB_ROOT}/.dhcp-validate.lock'
)
DHCP_VALIDATION_LOCK_WAIT_SECONDS = 10
# CGI writers must not wait forever for .inventory.lock: detached discovery/
# upgrade workers hold rolling shared locks across per-device SSH deploys and
# flock keeps granting new shared locks past a queued exclusive waiter, which
# would starve the request into the nginx 504 instead of a JSON refusal.
try:
    INVENTORY_LOCK_WAIT_SECONDS = float(
        os.environ.get('NFA_INVENTORY_LOCK_WAIT_SECONDS', '30'))
except ValueError:
    INVENTORY_LOCK_WAIT_SECONDS = 30.0
DHCP_DESIRED_STATE_FILE = os.environ.get(
    'NFA_DHCP_DESIRED_STATE_FILE',
    '/var/lib/nfa/provision-state/dhcp-desired-state',
)
NFA_CONF_FILE = os.environ.get('NFA_CONF_FILE', '/etc/nfa.conf')


def _mountinfo_path(value):
    """Decode one mountpoint field from Linux /proc/self/mountinfo."""
    for escaped, plain in (
        ('\\040', ' '), ('\\011', '\t'), ('\\012', '\n'), ('\\134', '\\')
    ):
        value = value.replace(escaped, plain)
    return os.path.normpath(value)


def is_direct_file_mount(path):
    """True only when the resolved file itself, not its directory, is mounted."""
    resolved = os.path.normpath(os.path.abspath(os.path.realpath(path)))
    try:
        metadata = os.stat(resolved, follow_symlinks=False)
        if not stat.S_ISREG(metadata.st_mode):
            return False
        with open('/proc/self/mountinfo', 'r', encoding='utf-8') as mountinfo:
            for line in mountinfo:
                fields = line.split(' - ', 1)[0].split()
                if len(fields) >= 5 and _mountinfo_path(fields[4]) == resolved:
                    return True
    except OSError:
        return False
    return False


def direct_file_mount_error(path):
    return OSError(
        'Provision cannot transactionally replace the legacy direct-file mount '
        f'{path}. Preserve the current file, remove its individual bind mount, '
        'and mount /home/nfa/nfa/config as a directory or named volume.'
    )

def _read_text_with_privileged_fallback(path, missing_ok=False):
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return handle.read()
    except FileNotFoundError:
        if missing_ok:
            return ''
        raise
    except PermissionError:
        result = subprocess.run(
            ['sudo', 'cat', path], capture_output=True, text=True, timeout=5
        )
        if result.returncode != 0:
            if missing_ok and not os.path.exists(path):
                return ''
            raise OSError(result.stderr.strip() or f'Could not read {path}')
        return result.stdout


def discovery_settings_revision(content):
    """Of these settings only: a change of any other in nfa.conf refused Save and Scan here."""
    import hashlib
    lines = re.findall(r'(?m)^(?:DISCOVERY_RANGE|SCAN_INTERVAL|AUTO_BASE_CONFIG|AUTO_ZTP_DISABLE|'
                       r'AUTO_SET_HOSTNAME)=.*$', content)
    return hashlib.sha256('\n'.join(lines).encode()).hexdigest()


def update_nfa_conf_values(updates, *, expected_revision=None):
    """Atomically update a set of allowlisted-style key/value settings."""
    if not updates:
        return
    normalized = {}
    for key, value in updates.items():
        key = str(key).strip()
        value = str(value)
        if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', key):
            raise ValueError(f'Invalid configuration key: {key}')
        if '\n' in value or '\r' in value or '\x00' in value:
            raise ValueError(f'Invalid value for {key}')
        normalized[key] = value

    with _exclusive_regular_lock(CONFIG_LOCK_FILE, DEFAULT_CONFIG_LOCK_FILE):
        original = _read_text_with_privileged_fallback(
            NFA_CONF_FILE, missing_ok=True
        )
        if expected_revision is not None and (
                not expected_revision
                or expected_revision != discovery_settings_revision(original)):
            raise ValueError('Discovery settings changed. Reload and review before saving.')
        lines = []
        found = set()
        for line in original.splitlines(keepends=True):
            matched = None
            for key in normalized:
                if line.startswith(f'{key}='):
                    matched = key
                    break
            if matched is None:
                lines.append(line)
            elif matched not in found:
                lines.append(f'{matched}={normalized[matched]}\n')
                found.add(matched)
            # Drop later duplicates of updated keys, mirroring
            # nfa_config_write._render_updates: the runtime parser
            # (bin/nfa-config) is last-wins, so a kept duplicate would
            # shadow the newly saved value for every shell entrypoint.
        if lines and not lines[-1].endswith(('\n', '\r')):
            lines[-1] += '\n'
        for key, value in normalized.items():
            if key not in found:
                lines.append(f'{key}={value}\n')
        content = ''.join(lines)
        try:
            mode = stat.S_IMODE(os.stat(NFA_CONF_FILE).st_mode)
        except OSError:
            mode = 0o660
        atomic_write_text(NFA_CONF_FILE, content, mode)
        if _read_text_with_privileged_fallback(NFA_CONF_FILE) != content:
            raise OSError('nfa.conf readback mismatch')
        return discovery_settings_revision(content)


def update_nfa_conf(key, value):
    update_nfa_conf_values({key: value})

def read_nfa_conf_values(*, with_revision=False):
    """Read a single generation of the discovery settings, including shell quoting."""
    import shlex
    with open(NFA_CONF_FILE, 'r', encoding='utf-8') as f:
        content = f.read()
    values = {}
    for line in content.splitlines():
        key, sep, raw = line.partition('=')
        if not sep or key not in ('DISCOVERY_RANGE', 'SCAN_INTERVAL', 'AUTO_BASE_CONFIG',
                                 'AUTO_ZTP_DISABLE', 'AUTO_SET_HOSTNAME'):
            continue
        # Match bin/nfa-config.decode_value without executing any expansions.
        try:
            raw = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^\s"'#][^\s"']*)\s+#.*)""", lambda m: m[1] or "", raw)     # a comment behind it
            tokens = shlex.split(raw.strip(), comments=False, posix=True)
        except ValueError as exc:
            raise OSError(f'Invalid quoting for {key}') from exc
        values[key] = tokens[0] if len(tokens) == 1 else raw.strip()
    if with_revision:
        return values, discovery_settings_revision(content)
    return values


def read_nfa_conf_key(key, default=''):
    try:
        return read_nfa_conf_values().get(key, default)
    except (OSError, UnicodeError):
        return default

def ip_range_to_list(range_str):
    """Expand bounded IPv4/IPv6 targets; never enumerate an unbounded subnet.

    Single addresses, comma-separated ranges and small CIDRs may be mixed.
    Link-local addresses require a collector interface (e.g. %eth0); range
    endpoints must use the same address family and scope. The 1500-target
    budget is checked before any segment is expanded.
    """
    from addressing import normalize_address
    if not range_str or not isinstance(range_str, str):
        return []
    segments = []
    total = 0
    try:
        for segment in range_str.split(','):
            segment = segment.strip()
            if not segment:
                continue
            if '/' in segment:
                address_text, prefix = segment.rsplit('/', 1)
                address = ipaddress.ip_address(normalize_address(address_text))
                scope = getattr(address, 'scope_id', None)
                network = ipaddress.ip_network(
                    f'{str(address).split("%", 1)[0]}/{prefix}', strict=False)
                start, end = int(network.network_address), int(network.broadcast_address)
                # Match ipaddress.hosts(): /31,/32 and /127,/128 include both
                # endpoints, IPv6 otherwise excludes the subnet-router anycast.
                if network.version == 4 and network.prefixlen < 31:
                    start, end = start + 1, end - 1
                elif network.version == 6 and network.prefixlen < 127:
                    start += 1
                family = network.version
            else:
                try:
                    address = ipaddress.ip_address(normalize_address(segment))
                    start = end = int(address)
                    family, scope = address.version, getattr(address, 'scope_id', None)
                except ValueError:
                    # A zone name itself may contain '-'; accept only a split
                    # whose two sides are complete valid addresses.
                    pair = None
                    for match in re.finditer('-', segment):
                        try:
                            left = ipaddress.ip_address(normalize_address(segment[:match.start()].strip()))
                            right = ipaddress.ip_address(normalize_address(segment[match.end():].strip()))
                        except ValueError:
                            continue
                        if left.version != right.version or getattr(left, 'scope_id', None) != getattr(right, 'scope_id', None):
                            continue
                        pair = left, right
                        break
                    if pair is None:
                        return []
                    left, right = pair
                    start, end = int(left), int(right)
                    family, scope = left.version, getattr(left, 'scope_id', None)
            if end < start:
                return []
            total += end - start + 1
            if total > 1500:
                return []
            segments.append((family, scope, start, end))
        result = []
        for family, scope, start, end in segments:
            address_type = ipaddress.IPv4Address if family == 4 else ipaddress.IPv6Address
            for value in range(start, end + 1):
                target = address_type(value)
                if target.is_unspecified or target.is_multicast:
                    return []
                text = str(target) + (f'%{scope}' if scope else '')
                result.append(normalize_address(text))
        return list(dict.fromkeys(result))
    except (ValueError, TypeError):
        return []

# Also check alternate path for dhcpd.hosts (some setups use dhcpd.host)
DHCP_HOSTS_ALT = DHCP_HOSTS_FILE.replace('dhcpd.hosts', 'dhcpd.host')

def get_dhcp_hosts_path():
    """Find the actual dhcpd.hosts file"""
    for p in [DHCP_HOSTS_FILE, DHCP_HOSTS_ALT]:
        if os.path.exists(p):
            return p
    # Default to primary path (will be created if needed)
    return DHCP_HOSTS_FILE

def result_json(data):
    print(json.dumps(data))
    sys.exit(0)

def error_json(msg):
    result_json({"success": False, "error": msg})


@contextmanager
def exclusive_file_lock(path):
    """Hold an exclusive advisory lock for a complete multi-file operation."""
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    handle = open(path, 'a+')
    try:
        try:
            os.chmod(path, 0o664)
        except OSError:
            pass
        if path == INVENTORY_LOCK_FILE:
            # Only CGI writers take the inventory lock through this manager;
            # bound the wait so rolling worker shared locks cannot starve
            # the request into the nginx 504. Worker job locks stay unbounded.
            flock_inventory_exclusive(handle)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def open_worker_lock(path):
    """The lock file of a job's worker, for both accounts: the pages of the container run as root."""
    handle = open(path, 'a+')
    try:
        os.chmod(path, 0o664)
    except OSError:
        pass
    return handle


def flock_inventory_exclusive(handle):
    """Bounded LOCK_EX for CGI inventory writers; workers wait unbounded."""
    deadline = time.monotonic() + INVENTORY_LOCK_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                result_json({
                    'success': False,
                    'error_code': 'inventory_busy',
                    'error': 'Inventory lock is busy, please retry',
                })
            time.sleep(0.2)


@contextmanager
def dhcp_operation_lock():
    """Reject overlapping DHCP lifecycle/config transactions across clients."""
    os.makedirs(os.path.dirname(DHCP_OPERATION_LOCK_FILE) or '.', exist_ok=True)
    handle = open(DHCP_OPERATION_LOCK_FILE, 'a+')
    try:
        try:
            os.chmod(DHCP_OPERATION_LOCK_FILE, 0o664)
        except OSError:
            pass
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def run_with_dhcp_operation_lock(callback):
    try:
        with dhcp_operation_lock():
            return callback()
    except BlockingIOError:
        result_json({
            'success': False,
            'error_code': 'dhcp_busy',
            'error': 'Another DHCP operation is already in progress',
        })


@contextmanager
def dhcp_validation_lock():
    """Give one request at a time the fixed-name DHCP validation candidate.

    Its own lock, not the DHCP operation lock: a save already holds that one
    while it validates, and flock would refuse the second descriptor.
    """
    os.makedirs(os.path.dirname(DHCP_VALIDATION_LOCK_FILE) or '.', exist_ok=True)
    handle = open(DHCP_VALIDATION_LOCK_FILE, 'a+')
    try:
        try:
            os.chmod(DHCP_VALIDATION_LOCK_FILE, 0o664)
        except OSError:
            pass
        deadline = time.monotonic() + DHCP_VALIDATION_LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # Waiting is safe; validating someone else's candidate is not.
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        'Another DHCP validation is already in progress; '
                        'retry in a moment'
                    )
                time.sleep(0.2)
        try:
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        handle.close()


def fsync_directory(path, strict=False):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        if strict:
            raise


def atomic_write_text(path, content, mode=0o664):
    """Write text with same-directory replace; fail loudly on every fallback."""
    logical_path = os.path.abspath(path)
    if os.path.islink(logical_path):
        path = os.path.realpath(logical_path)
    normalized_path = os.path.abspath(path)
    is_nfa_config = logical_path == '/etc/nfa.conf'
    expected_owner = None
    if is_nfa_config:
        mode = 0o660
        try:
            expected_owner = (
                pwd.getpwnam(NFA_USER).pw_uid,
                grp.getgrnam('www-data').gr_gid,
            )
        except KeyError as exc:
            raise OSError(f'Could not resolve NFA config ownership: {exc}') from exc
    directory = os.path.dirname(path) or '.'
    # A file that is put back may have a comment in another encoding.
    encoded = content if isinstance(content, bytes) else content.encode('utf-8')

    # A file bind mount is itself a mountpoint, so rename(2) cannot replace it.
    # Provision may update several inventory/DHCP files in one durable
    # transaction; discovering EBUSY after an earlier target was activated can
    # also make rollback hit EBUSY.  Reject a changing legacy target before the
    # first pathname mutation.  Setup's validated editor owns the explicitly
    # journaled compatibility path for service-owned app configuration.
    if is_direct_file_mount(normalized_path):
        try:
            current = snapshot_file(normalized_path)
        except (OSError, subprocess.SubprocessError):
            current = {}
        if current.get('exists') and current['content'] == encoded:
            return
        raise direct_file_mount_error(logical_path)

    tmp_path = None
    primary_error = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix='.%s.' % os.path.basename(path),
                                        suffix='.tmp', dir=directory)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, mode)
        if expected_owner is not None:
            chown = subprocess.run(
                ['sudo', 'chown', f'{expected_owner[0]}:{expected_owner[1]}', tmp_path],
                capture_output=True, text=True, timeout=5,
            )
            if chown.returncode != 0:
                raise OSError(
                    chown.stderr.strip() or f'Could not chown stage for {path}'
                )
        os.replace(tmp_path, path)
        tmp_path = None
        if expected_owner is None:
            os.chmod(path, mode)
        if expected_owner is not None:
            installed = os.stat(path, follow_symlinks=False)
            if (
                (installed.st_uid, installed.st_gid) != expected_owner
                or stat.S_IMODE(installed.st_mode) != mode
            ):
                raise OSError(f'Atomic replacement metadata mismatch for {path}')
        fsync_directory(directory)
        return
    except (OSError, subprocess.SubprocessError) as exc:
        primary_error = exc
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
        tmp_path = None
        # Docker persists /etc/nfa.conf through a symlink into a writable
        # system-config volume. Replacing the logical symlink through the
        # privileged fallback would sever persistence; fail instead.
        if is_nfa_config and logical_path != normalized_path:
            raise

    # Root-owned compatibility path.  Never copy directly over the live file:
    # that truncates it before the new bytes are durable and can leave a
    # partial config after power loss.  Only fixed, sudoers-allowlisted targets
    # may use this path; the final operation is a same-directory atomic rename.
    privileged_targets = {
        '/etc/nfa.conf',
        '/etc/dhcp/dhcpd.conf',
        '/etc/dhcp/dhcpd.hosts',
        '/etc/dhcp/dhcpd.host',
        '/etc/default/isc-dhcp-server',
    }
    if logical_path not in privileged_targets:
        # This fallback is reached for *any* failure of the primary path, so
        # naming a single presumed cause here is what previously sent operators
        # after a root-owned file that was never root-owned. Report the real
        # errno and the directory the rename needs.
        raise OSError(
            f'Could not atomically replace {path}: {primary_error}. '
            f'A temporary file is staged in {directory} and renamed over the '
            f'target, so {directory} must be writable by this user.'
        ) from primary_error
    root_stage = logical_path + '.nfa-root-stage'
    fd, staged = tempfile.mkstemp(prefix='nfa-write-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        proc = subprocess.run(
            ['sudo', 'cp', '--remove-destination', '--', staged, root_stage],
            capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            raise OSError(proc.stderr.strip() or f'Could not stage {path}')
        chmod = subprocess.run(['sudo', 'chmod', format(mode, 'o'), root_stage],
                               capture_output=True, text=True, timeout=5)
        if chmod.returncode != 0:
            raise OSError(chmod.stderr.strip() or f'Could not chmod stage for {path}')
        if expected_owner is not None:
            chown = subprocess.run(
                ['sudo', 'chown', f'{expected_owner[0]}:{expected_owner[1]}', root_stage],
                capture_output=True, text=True, timeout=5,
            )
            if chown.returncode != 0:
                raise OSError(
                    chown.stderr.strip() or f'Could not chown stage for {path}'
                )
        synced = subprocess.run(
            ['sudo', 'sync', '-f', root_stage], capture_output=True,
            text=True, timeout=15,
        )
        if synced.returncode != 0:
            raise OSError(
                synced.stderr.strip() or f'Could not sync stage for {path}'
            )
        replace = subprocess.run(
            ['sudo', 'mv', '-fT', '--', root_stage, logical_path],
            capture_output=True, text=True, timeout=15,
        )
        if replace.returncode != 0:
            raise OSError(
                replace.stderr.strip() or f'Could not atomically replace {path}'
            )
        parent_synced = subprocess.run(
            ['sudo', 'sync', '-f', os.path.dirname(logical_path) or '/'],
            capture_output=True, text=True, timeout=15,
        )
        if parent_synced.returncode != 0:
            raise OSError(
                parent_synced.stderr.strip() or
                f'Could not sync parent directory for {path}'
            )
        if snapshot_file(logical_path)['content'] != encoded:
            raise OSError(f'Atomic replacement readback mismatch for {path}')
        if expected_owner is not None:
            installed = os.stat(logical_path, follow_symlinks=False)
            if (
                (installed.st_uid, installed.st_gid) != expected_owner
                or stat.S_IMODE(installed.st_mode) != mode
            ):
                raise OSError(f'Atomic replacement metadata mismatch for {path}')
    finally:
        try:
            os.unlink(staged)
        except OSError:
            pass
        # A failed chmod/mv may leave the fixed stage behind.  It is never a
        # live config, but remove it so a later transaction cannot inherit it.
        subprocess.run(
            ['sudo', 'rm', '-f', root_stage], capture_output=True,
            text=True, timeout=5,
        )


def run_checked(command, *, input_text=None, timeout=15):
    result = subprocess.run(
        command, input=input_text, capture_output=True, text=True, timeout=timeout
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or 'command failed').strip()
        raise OSError(detail[:500])
    return result


def ensure_managed_directory(path, mode=0o775):
    try:
        os.makedirs(path, mode=mode, exist_ok=True)
    except PermissionError:
        run_checked(['sudo', 'mkdir', '-p', path], timeout=10)
    run_checked(['sudo', 'chown', f'{NFA_USER}:www-data', path], timeout=5)
    run_checked(['sudo', 'chmod', format(mode, 'o'), path], timeout=5)


def write_managed_text(path, content, mode=0o664):
    """Verify bytes, permissions and ownership before publishing ZTP inputs."""
    target = os.path.realpath(path)
    if is_direct_file_mount(target):
        if _read_text_with_privileged_fallback(target) == content:
            return
        raise direct_file_mount_error(path)
    directory = os.path.dirname(target)
    raw = content.encode('utf-8')
    fd, stage = tempfile.mkstemp(prefix='.ztp-', dir=directory)
    try:
        with os.fdopen(fd, 'w+b') as handle:
            handle.write(raw)
            handle.flush()
            handle.seek(0)
            if handle.read() != raw:
                raise OSError(f'Write verification failed for {path}')
            os.fchmod(handle.fileno(), mode)
            run_checked(['sudo', 'chown', f'{NFA_USER}:www-data', stage], timeout=5)
            os.fsync(handle.fileno())
        os.replace(stage, target)
    finally:
        if os.path.exists(stage):
            os.unlink(stage)
    fsync_directory(directory)


def snapshot_file(path):
    if not os.path.exists(path):
        return {'exists': False, 'content': b'', 'mode': 0o664}
    try:
        with open(path, 'rb') as handle:
            content = handle.read()
    except PermissionError:
        result = subprocess.run(
            ['sudo', 'cat', path], capture_output=True, timeout=10
        )
        if result.returncode != 0:
            detail = (result.stderr or b'').decode('utf-8', 'replace').strip()
            raise OSError(detail or f'Could not snapshot {path}')
        content = result.stdout
    return {
        'exists': True,
        'content': content,
        'mode': os.stat(path).st_mode & 0o777,
    }


def restore_file_snapshot(path, snapshot):
    if snapshot.get('exists'):
        atomic_write_text(path, snapshot.get('content', b''), snapshot.get('mode', 0o664))
        return
    if not os.path.exists(path):
        return
    try:
        os.unlink(path)
    except PermissionError:
        proc = subprocess.run(['sudo', 'rm', '-f', path], capture_output=True,
                              text=True, timeout=5)
        if proc.returncode != 0:
            raise OSError(proc.stderr.strip() or f'Could not remove {path}')


def _transaction_allowed_paths():
    """Return only paths that Provision is allowed to recover from a journal."""
    paths = {
        os.path.abspath(INVENTORY_FILE),
        os.path.abspath(get_dhcp_hosts_path()),
        os.path.abspath(os.path.join(NFA_DIR, 'devices.yaml')),
        os.path.abspath(os.path.join(NFA_DIR, 'tracking.yaml')),
        os.path.abspath(os.path.join(NFA_DIR, 'bmc.yaml')),
        os.path.abspath(os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf')),
        os.path.abspath(ISC_DHCP_DEFAULT_FILE),
    }
    # Transactions store resolved symlink targets so Docker's persistent
    # volume backing files are recovered rather than replacing the links.
    return paths | {os.path.realpath(path) for path in paths}


def _encode_transaction_snapshot(snapshot):
    content = snapshot.get('content', b'')
    if isinstance(content, str):
        content = content.encode('utf-8')
    return {
        'exists': bool(snapshot.get('exists')),
        'mode': int(snapshot.get('mode', 0o664)),
        'content_b64': base64.b64encode(content).decode('ascii'),
        'sha256': hashlib.sha256(content).hexdigest(),
    }


def _decode_transaction_snapshot(encoded):
    try:
        content = base64.b64decode(
            str(encoded.get('content_b64', '')).encode('ascii'), validate=True
        )
        expected = str(encoded.get('sha256', ''))
        if hashlib.sha256(content).hexdigest() != expected:
            raise ValueError('snapshot checksum mismatch')
        mode = int(encoded.get('mode', 0o664))
        if mode < 0 or mode > 0o777:
            raise ValueError('invalid snapshot mode')
        return {
            'exists': bool(encoded.get('exists')),
            'mode': mode,
            'content': content,
        }
    except Exception as exc:
        raise RuntimeError(f'Invalid Provision transaction snapshot: {exc}') from exc


def _write_provision_transaction(journal):
    os.makedirs(os.path.dirname(PROVISION_TRANSACTION_FILE) or '.', exist_ok=True)
    content = json.dumps(journal, indent=2) + '\n'
    if len(content.encode('utf-8')) > 32 * 1024 * 1024:
        raise RuntimeError('Provision transaction is unexpectedly large')
    atomic_write_text(PROVISION_TRANSACTION_FILE, content, 0o600)
    fsync_directory(
        os.path.dirname(PROVISION_TRANSACTION_FILE) or '.', strict=True
    )


def _load_provision_transaction():
    if not os.path.exists(PROVISION_TRANSACTION_FILE):
        return None
    if os.path.islink(PROVISION_TRANSACTION_FILE):
        raise RuntimeError('Provision transaction marker must not be a symlink')
    if os.path.getsize(PROVISION_TRANSACTION_FILE) > 32 * 1024 * 1024:
        raise RuntimeError('Provision transaction marker is unexpectedly large')
    with open(PROVISION_TRANSACTION_FILE, 'r', encoding='utf-8') as handle:
        journal = json.load(handle)
    if journal.get('version') != 1 or not isinstance(journal.get('entries'), list):
        raise RuntimeError('Unsupported Provision transaction marker')
    if journal.get('phase') not in ('prepared', 'activating', 'committed'):
        raise RuntimeError('Invalid Provision transaction phase')
    allowed = _transaction_allowed_paths()
    seen = set()
    for entry in journal['entries']:
        path = os.path.abspath(str(entry.get('path', '')))
        if path not in allowed or path in seen:
            raise RuntimeError('Provision transaction contains an invalid target')
        seen.add(path)
        entry['path'] = path
        _decode_transaction_snapshot(entry.get('old', {}))
        _decode_transaction_snapshot(entry.get('new', {}))
    return journal


def _clear_provision_transaction():
    try:
        os.unlink(PROVISION_TRANSACTION_FILE)
    except FileNotFoundError:
        return
    fsync_directory(
        os.path.dirname(PROVISION_TRANSACTION_FILE) or '.', strict=True
    )


def begin_provision_transaction(kind, candidates, service_before, service_after):
    """Durably record old/new generations before the first live write."""
    if os.path.exists(PROVISION_TRANSACTION_FILE):
        raise RuntimeError(
            'A previous Provision transaction requires recovery before saving'
        )

    # Preflight every candidate before publishing the transaction authority or
    # changing the first target.  A legacy single-file Docker bind mount cannot
    # participate in rename-based atomic activation/rollback.  Unchanged
    # direct-mounted members are harmless no-ops; changing ones must migrate to
    # the documented config-directory volume first.
    for candidate_path, candidate_content, _candidate_mode in candidates:
        resolved_candidate = os.path.abspath(candidate_path)
        if os.path.islink(resolved_candidate):
            resolved_candidate = os.path.realpath(resolved_candidate)
        if not is_direct_file_mount(resolved_candidate):
            continue
        current = snapshot_file(resolved_candidate)
        candidate_bytes = candidate_content.encode('utf-8')
        if not current.get('exists') or current.get('content') != candidate_bytes:
            raise direct_file_mount_error(candidate_path)

    entries = []
    allowed = _transaction_allowed_paths()
    for path, content, mode in candidates:
        path = os.path.abspath(path)
        if os.path.islink(path):
            path = os.path.realpath(path)
        if path not in allowed:
            raise RuntimeError(f'Refusing unmanaged transaction target: {path}')
        old = snapshot_file(path)
        new_bytes = content.encode('utf-8')
        entries.append({
            'path': path,
            'old': _encode_transaction_snapshot(old),
            'new': _encode_transaction_snapshot({
                'exists': True, 'content': new_bytes, 'mode': mode,
            }),
        })
    journal = {
        'version': 1,
        'id': str(uuid.uuid4()),
        'kind': str(kind),
        'phase': 'prepared',
        'created_at': int(time.time()),
        'service_before': service_before,
        'service_after': service_after,
        'entries': entries,
    }
    _write_provision_transaction(journal)
    return journal


def mark_provision_transaction(journal, phase):
    if phase not in ('activating', 'committed'):
        raise ValueError('Invalid Provision transaction phase transition')
    previous_phase = journal.get('phase')
    journal['phase'] = phase
    journal['updated_at'] = int(time.time())
    try:
        _write_provision_transaction(journal)
    except Exception:
        journal['phase'] = previous_phase
        raise


def _apply_provision_transaction_generation(journal, generation):
    for entry in journal['entries']:
        snapshot = _decode_transaction_snapshot(entry[generation])
        restore_file_snapshot(entry['path'], snapshot)
        target = (
            os.path.realpath(entry['path'])
            if os.path.islink(entry['path']) else entry['path']
        )
        fsync_directory(os.path.dirname(target) or '.', strict=True)
        if snapshot['exists']:
            current = snapshot_file(entry['path'])
            if current['content'] != snapshot['content']:
                raise RuntimeError(
                    f'Provision transaction readback mismatch: {entry["path"]}'
                )


def sync_provision_transaction_targets(journal):
    """Verify and require durability for every activated transaction target."""
    for entry in journal['entries']:
        path = entry['path']
        expected = _decode_transaction_snapshot(entry['new'])
        current = snapshot_file(path)
        if not current.get('exists') or current.get('content') != expected['content']:
            raise RuntimeError(f'Provision transaction readback mismatch: {path}')
        target = os.path.realpath(path) if os.path.islink(path) else path
        fsync_directory(os.path.dirname(target) or '.', strict=True)


def _restore_dhcp_service_state(state):
    if state == 'running':
        ok, detail = restart_dhcp()
        if not ok:
            raise RuntimeError(detail or 'Could not restore running DHCP state')
    elif state == 'stopped':
        stop_dhcp_best_effort()
        if dhcp_is_running():
            raise RuntimeError('Could not restore stopped DHCP state')


def _finish_provision_transaction(journal, generation, service):
    """Put one generation in place. Returns what is wrong with DHCP, or ''.

    The marker goes as soon as the files are there. A server that does not start
    again has its own buttons and log on the page; with the marker it closed the
    whole page, these included, and every call wrote the same files once more.
    """
    _apply_provision_transaction_generation(journal, generation)
    _clear_provision_transaction()
    try:
        _restore_dhcp_service_state(service)
    except Exception as exc:
        return str(exc)
    return ''


def rollback_provision_transaction(journal):
    problem = _finish_provision_transaction(journal, 'old', journal.get('service_before'))
    return f'The previous files are back, but DHCP is not as it was: {problem}' if problem else ''


def recover_pending_provision_transaction(bounded=False):
    """Recover a crash-interrupted inventory/DHCP transaction on re-entry."""
    os.makedirs(os.path.dirname(DHCP_OPERATION_LOCK_FILE) or '.', exist_ok=True)
    os.makedirs(os.path.dirname(INVENTORY_LOCK_FILE) or '.', exist_ok=True)
    dhcp_lock = open(DHCP_OPERATION_LOCK_FILE, 'a+')
    lock = None
    try:
        # Match the save path's DHCP -> inventory lock order. Taking these even
        # when no marker was visible closes the check-then-write race with a
        # transaction that is just about to publish its durable authority.
        fcntl.flock(dhcp_lock.fileno(), fcntl.LOCK_EX)
        lock = open(INVENTORY_LOCK_FILE, 'a+')
        if bounded:
            flock_inventory_exclusive(lock)
        else:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if not os.path.exists(PROVISION_TRANSACTION_FILE):
            return False
        journal = _load_provision_transaction()
        if journal is None:
            return False
        if journal['phase'] == 'committed':
            problem = _finish_provision_transaction(journal, 'new', journal.get('service_after'))
        else:
            problem = rollback_provision_transaction(journal)
        if problem:
            print('Provision recovery: ' + problem, file=sys.stderr)
        return True
    finally:
        if lock is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            lock.close()
        fcntl.flock(dhcp_lock.fileno(), fcntl.LOCK_UN)
        dhcp_lock.close()


def inventory_revision():
    digest = hashlib.sha256()
    for path in (INVENTORY_FILE, get_dhcp_hosts_path(),
                 os.path.join(NFA_DIR, 'devices.yaml')):
        digest.update(path.encode('utf-8') + b'\0')
        try:
            with open(path, 'rb') as handle:
                while True:
                    chunk = handle.read(65536)
                    if not chunk:
                        break
                    digest.update(chunk)
        except FileNotFoundError:
            digest.update(b'<missing>')
    return 'sha256:' + digest.hexdigest()


def is_valid_provision_hostname(value):
    """Match the existing Inventory hostname contract without URL metacharacters."""
    return bool(re.fullmatch(
        r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', str(value or '')
    ))


def same_switch_name(running, wanted):
    """True for DC1-LEAF-01 and dc1-leaf-01, and for leaf02 and leaf02.dc1.example.com. Two domains are two switches."""
    running, wanted = (str(name or '').rstrip('.').casefold() for name in (running, wanted))
    return running == wanted or (('.' in running) != ('.' in wanted)
                                 and running.partition('.')[0] == wanted.partition('.')[0])


def set_hostname_shell(name):
    """Give a switch its name with NVUE, and change nothing else.

    "nv config apply" writes the interfaces and FRR of the switch from what NVUE knows: over the
    files of a switch that is configured by hand, and with whatever somebody else has staged.
    """
    from files_by_hand import guard_shell
    quoted = shlex.quote(name)
    return (
        guard_shell('apply', 'This switch is configured by files ({files}), which NVUE would overwrite. Set its hostname there.') +
        "pending=$(sudo -n nv config diff) || [ -n \"$pending\" ] || { echo 'NVUE does not answer.' >&2; exit 4; }; "
        "if [ -n \"$(printf %s \"$pending\" | tr -d '[:space:][]{}')\" ]; then "
        "echo 'Somebody has staged changes on this switch (sudo nv config diff). Apply or detach them, then scan again.' >&2; exit 3; fi; "
        f"sudo -n nv set system hostname {quoted} && sudo -n nv config apply -y || {{ sudo -n nv config detach >/dev/null 2>&1; exit 1; }}; "
        f"test \"$(hostname)\" = {quoted}; "
        f"printf '%s\\n' {quoted} | sudo -n tee {HOSTNAME_STATE_FILE} >/dev/null"
    )


def normalize_inventory_bindings(bindings):
    """Validate and normalize the canonical inventory before any file write."""
    from addressing import normalize_address, address_family
    if not isinstance(bindings, list):
        raise ValueError('bindings must be a list')
    if len(bindings) > 10000:
        raise ValueError('inventory is too large (max 10000 entries)')
    normalized = []
    seen = {'hostname': {}, 'ip': {}, 'mac': {}, 'serial': {}}

    def unique(kind, value, hostname):
        if not value:
            return
        key = value if kind == 'ip' else value.lower()
        if kind == 'hostname':
            key = key.rstrip('.')
        previous = seen[kind].get(key)
        if previous:
            raise ValueError(f'Duplicate {kind} "{value}" ({previous}, {hostname})')
        seen[kind][key] = hostname

    for index, raw in enumerate(bindings, 1):
        if not isinstance(raw, dict):
            raise ValueError(f'Inventory row {index} must be an object')
        hostname = str(raw.get('hostname', '')).strip()
        mac = str(raw.get('mac', '')).strip().lower()
        ip = str(raw.get('ip', '')).strip()
        serial = normalize_identity_serial(raw.get('serial'))
        role = str(raw.get('role', '')).strip().lower()
        raw_dhcp = raw.get('dhcp', True)
        if not isinstance(raw_dhcp, bool):
            raise ValueError(f'Inventory row {index} has an invalid DHCP flag')
        if not isinstance(raw.get('commented', False), bool):
            raise ValueError(f'Inventory row {index} has an invalid commented flag')
        dhcp = raw_dhcp
        if (not is_valid_provision_hostname(hostname) or '..' in hostname
                or hostname.rstrip('.').lower() in {'created', 'device-name', 'summary'}):
            raise ValueError(f'Inventory row {index} has an invalid hostname')
        if ip:
            try:
                ip = normalize_address(ip)
            except ValueError:
                raise ValueError(f'Inventory row {index} has an invalid IP address: {ip}')
            # IPv6 management is monitor-only; never produce DHCPv6/ZTP state.
            if address_family(ip) == 6:
                dhcp = False
        placeholder_mac = not mac or mac == '-' or 'x' in mac
        if placeholder_mac:
            mac = '-'
        elif not re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', mac):
            raise ValueError(f'Inventory row {index} has an invalid MAC address: {mac}')
        # Match the group alphabet accepted by IPAM and parse_devices.
        if role and not re.fullmatch(r'[a-z0-9_.-]+', role):
            raise ValueError(f'Inventory row {index} has an invalid role: {role}')
        if serial and (len(serial) > 128 or re.search(r'[\x00-\x1f\x7f]', serial)):
            raise ValueError(f'Inventory row {index} has an invalid serial number')
        if not ip and not placeholder_mac:
            raise ValueError(f'Inventory row {index} has a MAC but no IP address')
        unique('hostname', hostname, hostname)
        unique('ip', ip, hostname)
        if not placeholder_mac:
            unique('mac', mac, hostname)
        unique('serial', serial, hostname)
        inv_status = str(raw.get('inv_status', '')).strip()
        # A previous scan's planned flag may predate a MAC edit. Recompute
        # monitoring eligibility for Save, Discover export and Rebuild alike.
        if raw.get('commented') is True or not ip or (dhcp and placeholder_mac):
            inv_status = 'planned'
        elif inv_status == 'planned':
            inv_status = 'active'
        normalized.append({
            'hostname': hostname,
            'mac': mac,
            'ip': ip,
            'serial': serial,
            'role': role,
            'inv_status': inv_status,
            'dhcp': dhcp,
        })
        if raw.get('commented') is True:
            normalized[-1]['commented'] = True
    return normalized


def normalize_identity_mac(value):
    value = str(value or '').strip().lower()
    if re.fullmatch(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', value):
        return value
    return ''


def normalize_identity_serial(value):
    value = str(value or '').strip()
    if value.lower() in ('', '-', 'na', 'n/a', 'not specified', 'none'):
        return ''
    return value


def normalize_serial_mappings(mappings):
    """Validate a one-to-one serial-to-hostname config-selection map."""
    if not isinstance(mappings, list):
        raise ValueError('mappings must be a list')
    if len(mappings) > 10000:
        raise ValueError('serial mapping is too large (max 10000 entries)')
    normalized = []
    seen_serials = {}
    seen_hostnames = {}
    for index, raw in enumerate(mappings, 1):
        if not isinstance(raw, dict):
            raise ValueError(f'Serial mapping row {index} must be an object')
        raw_serial = raw.get('serial', '')
        raw_hostname = raw.get('hostname', '')
        if not isinstance(raw_serial, str) or not isinstance(raw_hostname, str):
            raise ValueError(f'Serial mapping row {index} must contain text values')
        serial = normalize_identity_serial(raw_serial)
        hostname = raw_hostname.strip()
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', serial):
            raise ValueError(f'Serial mapping row {index} has an invalid serial number')
        if not is_valid_provision_hostname(hostname):
            raise ValueError(f'Serial mapping row {index} has an invalid hostname')
        serial_key = serial.casefold()
        hostname_key = hostname.rstrip('.').casefold()
        if serial_key in seen_serials:
            raise ValueError(
                f'Duplicate serial "{serial}" (rows {seen_serials[serial_key]} and {index})'
            )
        if hostname_key in seen_hostnames:
            raise ValueError(
                f'Duplicate hostname "{hostname}" '
                f'(rows {seen_hostnames[hostname_key]} and {index})'
            )
        seen_serials[serial_key] = index
        seen_hostnames[hostname_key] = index
        normalized.append({'serial': serial, 'hostname': hostname})
    return normalized


def evaluate_device_identity(binding, observed_mac='', observed_serial=''):
    """Require at least one live identity match and reject every live mismatch."""
    expected_mac = normalize_identity_mac(binding.get('mac', ''))
    expected_serial = normalize_identity_serial(binding.get('serial', ''))
    observed_mac = normalize_identity_mac(observed_mac)
    observed_serial = normalize_identity_serial(observed_serial)
    matches = []
    mismatches = []

    if expected_mac and observed_mac:
        if expected_mac == observed_mac:
            matches.append('MAC')
        else:
            mismatches.append(
                f'MAC expected {expected_mac}, observed {observed_mac}'
            )
    if expected_serial and observed_serial:
        # As in the ZTP mapping, case makes no other device.
        if expected_serial.casefold() == observed_serial.casefold():
            matches.append('serial')
        else:
            mismatches.append(
                f'serial expected {expected_serial}, observed {observed_serial}'
            )

    if mismatches:
        return False, 'Identity mismatch: ' + '; '.join(mismatches)
    if matches:
        return True, 'Verified by ' + ' and '.join(matches)
    if not expected_mac and not expected_serial:
        return False, 'Inventory has no MAC or serial for identity verification'
    return False, 'Live MAC/serial identity could not be verified'


def remote_identity_guard_shell(expected_mac='', expected_serial=''):
    """Return a fail-closed shell guard for use immediately before mutation."""
    expected_mac = normalize_identity_mac(expected_mac)
    expected_serial = normalize_identity_serial(expected_serial)
    if not expected_mac and not expected_serial:
        return "echo 'Device identity is not configured' >&2; exit 42"
    return f'''EXPECTED_MAC={shlex.quote(expected_mac)}
EXPECTED_SERIAL={shlex.quote(expected_serial)}
ACTUAL_MAC="$(cat /sys/class/net/eth0/address 2>/dev/null | head -1 | tr '[:upper:]' '[:lower:]' || true)"
ACTUAL_SERIAL="$(sudo -n dmidecode -s system-serial-number 2>/dev/null | head -1 || true)"
IDENTITY_MATCHES=0
if [ -n "$EXPECTED_MAC" ] && [ -n "$ACTUAL_MAC" ]; then
  if [ "$EXPECTED_MAC" != "$ACTUAL_MAC" ]; then
    echo "Device identity mismatch: expected MAC $EXPECTED_MAC, observed $ACTUAL_MAC" >&2
    exit 42
  fi
  IDENTITY_MATCHES=$((IDENTITY_MATCHES + 1))
fi
if [ -n "$EXPECTED_SERIAL" ] && [ -n "$ACTUAL_SERIAL" ]; then
  if [ "$(printf '%s' "$EXPECTED_SERIAL" | tr '[:upper:]' '[:lower:]')" != \
       "$(printf '%s' "$ACTUAL_SERIAL" | tr '[:upper:]' '[:lower:]')" ]; then
    echo "Device identity mismatch: expected serial $EXPECTED_SERIAL, observed $ACTUAL_SERIAL" >&2
    exit 42
  fi
  IDENTITY_MATCHES=$((IDENTITY_MATCHES + 1))
fi
if [ "$IDENTITY_MATCHES" -eq 0 ]; then
  echo 'Live device identity could not be verified' >&2
  exit 42
fi
echo NFA_IDENTITY_OK'''


@contextmanager
def inventory_shared_lock():
    """Keep inventory identity assignments stable through a remote mutation."""
    lock = open(INVENTORY_LOCK_FILE, 'a+')
    fcntl.flock(lock.fileno(), fcntl.LOCK_SH)
    try:
        yield
    finally:
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        lock.close()


def _valid_ssh_username(value):
    from parse_devices import SSH_USERNAME_RE
    text = str(value or '').strip()
    if text and not SSH_USERNAME_RE.fullmatch(text):
        raise ValueError('Invalid SSH username')
    return text


def _devices_yaml_ssh_users():
    """Use the same validated account as the collector, including domain and tagged names."""
    from parse_devices import load_provision_devices
    path = os.path.join(NFA_DIR, 'devices.yaml')
    if not os.path.exists(path):
        return 'cumulus', {}, {}
    default_user, rows = load_provision_devices(path)
    by_ip = {ip: user for ip, user, _, _ in rows}
    by_hostname = {hostname.rstrip('.').lower(): user for _, user, hostname, _ in rows}
    return default_user, by_ip, by_hostname


def resolve_device_ssh_username(hostname='', ip='', explicit='', user_map=None):
    """Resolve the SSH username for a target device from explicit input or devices.yaml."""
    explicit_valid = _valid_ssh_username(explicit)
    if explicit_valid:
        return explicit_valid
    if user_map is None:
        user_map = _devices_yaml_ssh_users()
    default_user, by_ip, by_hostname = user_map
    ip_text = str(ip or '').strip()
    if ip_text:
        try:
            from addressing import normalize_address
            ip_key = normalize_address(ip_text)
        except ValueError:
            ip_key = ip_text
        if ip_key in by_ip:
            return by_ip[ip_key]
    host_key = str(hostname or '').strip().removesuffix('.').lower()
    if host_key and host_key in by_hostname:
        return by_hostname[host_key]
    return default_user or 'cumulus'


def _devices_yaml_targets():
    """(ip, hostname) for every device NFA monitors, from devices.yaml."""
    from parse_devices import get_all_devices, load_devices_yaml
    path = os.path.join(NFA_DIR, 'devices.yaml')
    if not os.path.exists(path):
        return []
    try:
        config = load_devices_yaml(path)
    except (SystemExit, OSError, ValueError):
        return []
    entries = config.get('devices', config)
    if not isinstance(entries, dict):
        return []
    # Supplementing the inventory is best-effort. Apply the collector's
    # normalization per row so one invalid entry cannot hide valid devices.
    targets = []
    for ip, value in entries.items():
        if ip in ('defaults', 'endpoint_hosts', 'inactive_ssh_users'):
            continue
        try:
            rows = get_all_devices({'defaults': config.get('defaults', {}),
                                    'devices': {ip: value}})
        except SystemExit:
            continue
        targets.extend((ip, hostname) for ip, _, hostname, _ in rows)
    return targets


def _monitored_device_macs():
    """hostname (lowercased) -> management MAC, as collected by assets.sh.

    Only the MAC is imported. assets.sh rewrites spaces in the serial to '-'
    while the on-device guard compares dmidecode's raw output, so importing a
    serial from here could fail a device whose MAC already proves its identity.
    """
    macs = {}
    try:
        with open(os.path.join(WEB_ROOT, 'device-cache.json'), 'r',
                  encoding='utf-8') as handle:
            cache = json.load(handle)
    except Exception:
        return macs
    if not isinstance(cache, dict):
        return macs
    for hostname, info in cache.items():
        if not isinstance(info, dict):
            continue
        mac = normalize_identity_mac(info.get('mac', ''))
        if mac:
            macs[str(hostname).strip().removesuffix('.').lower()] = mac
    return macs


def supplement_with_monitored_devices(canonical):
    """Give a DHCP-free fabric an identity source for the fail-closed guard.

    Upgrade and base-config targets are chosen from devices.yaml, but identity
    used to come only from DHCP records, so a site that never used NFA's
    DHCP/ZTP could not authorize any of the devices it monitors.  NFA's own
    asset collection already reads each device's management MAC over SSH, which
    is the exact value remote_identity_guard_shell() re-checks on the box.

    DHCP/inventory records stay authoritative and nothing here is written back.
    """
    from addressing import normalize_address
    targets = _devices_yaml_targets()
    if not targets:
        return canonical
    macs = _monitored_device_macs()
    known_hostnames = {b['hostname'].removesuffix('.').lower() for b in canonical}
    known_ips = {b['ip'] for b in canonical if b['ip']}
    # A MAC claimed by two records makes identity ambiguous; first claim wins
    used_macs = {b['mac'] for b in canonical if b['mac'] != '-'}

    for binding in canonical:
        if binding['mac'] != '-' or binding['serial']:
            continue
        mac = macs.get(binding['hostname'].removesuffix('.').lower(), '')
        if mac and mac not in used_macs:
            binding['mac'] = mac
            used_macs.add(mac)

    merged = list(canonical)
    for raw_ip, hostname in targets:
        if len(merged) >= 10000:
            break
        if hostname.removesuffix('.').lower() in known_hostnames or raw_ip in known_ips:
            continue
        if not is_valid_provision_hostname(hostname):
            continue
        try:
            ip = normalize_address(raw_ip)
        except ValueError:
            continue
        if ip in known_ips:
            continue
        mac = macs.get(hostname.removesuffix('.').lower(), '')
        if mac in used_macs:
            mac = ''
        # Devices with no known MAC are still listed: the caller then reports
        # the missing identity instead of claiming the device is unknown.
        merged.append({
            'hostname': hostname, 'mac': mac or '-', 'ip': ip, 'serial': '',
            'role': '', 'inv_status': 'monitored', 'dhcp': False,
        })
        known_hostnames.add(hostname.removesuffix('.').lower())
        known_ips.add(ip)
        if mac:
            used_macs.add(mac)
    return merged


def _load_canonical_inventory_bindings_unlocked(include_monitored=False):
    normalized = normalize_inventory_bindings(dhcp_hosts_bindings_unlocked())
    if include_monitored:
        normalized = supplement_with_monitored_devices(normalized)
    return normalized


def load_canonical_inventory_bindings(include_monitored=False):
    """Read a normalized inventory snapshot under the shared inventory lock.

    Callers that authorize a device mutation pass include_monitored=True.  The
    discovery sweep deliberately does not: it classifies what is already in the
    inventory against what it finds on the wire.
    """
    with inventory_shared_lock():
        return _load_canonical_inventory_bindings_unlocked(include_monitored)


def canonicalize_inventory_target(device, bindings=None):
    """Resolve hostname+IP to current inventory identity and reject stale input."""
    from addressing import normalize_address
    hostname = str(device.get('hostname', '')).strip()
    raw_ip = str(device.get('ip', '')).strip()
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', hostname):
        raise ValueError('Invalid device hostname')
    try:
        ip = normalize_address(raw_ip)
    except ValueError as exc:
        raise ValueError(f'Invalid device IP: {raw_ip}') from exc
    if bindings is None:
        bindings = load_canonical_inventory_bindings(include_monitored=True)
    binding = next((
        item for item in bindings
        if item.get('hostname', '').removesuffix('.').lower() == hostname.removesuffix('.').lower()
        and item.get('ip') == ip
    ), None)
    if binding is None:
        raise ValueError(
            f'{hostname} at {ip} no longer matches the current inventory'
        )
    current_mac = normalize_identity_mac(binding.get('mac', ''))
    current_serial = normalize_identity_serial(binding.get('serial', ''))
    if not current_mac and not current_serial:
        raise ValueError(
            f'{binding["hostname"]} has no inventory MAC or serial for identity verification'
        )
    requested_mac = normalize_identity_mac(device.get('expected_mac', ''))
    requested_serial = normalize_identity_serial(device.get('expected_serial', ''))
    # A field that was blank at selection can be filled in while a job runs.
    # Only a value that was there and differs now can mean another switch.
    if requested_mac != current_mac and \
            str(device.get('expected_mac') or '').strip() not in ('', '-'):
        raise ValueError('Inventory MAC changed after target selection')
    if requested_serial and requested_serial.casefold() != current_serial.casefold():
        raise ValueError('Inventory serial changed after target selection')
    canonical = dict(device)
    _resolver = globals().get('resolve_device_ssh_username')
    explicit_user = str(device.get('username', '') or '').strip()
    if callable(_resolver):
        resolved_user = _resolver(
            hostname=binding['hostname'], ip=ip, explicit=explicit_user
        )
    else:
        from parse_devices import SSH_USERNAME_RE
        resolved_user = (
            explicit_user
            if SSH_USERNAME_RE.fullmatch(explicit_user)
            else 'cumulus'
        )
    canonical.update({
        'hostname': binding['hostname'], 'ip': ip,
        'expected_mac': current_mac, 'expected_serial': current_serial,
        'username': resolved_user,
    })
    return canonical

# ======================== BINDINGS ========================

FOREIGN_DHCP_HEADING = '# Not from Inventory, left as they are'
DHCP_HOST_PATTERN = re.compile(r'(?:^|(?<=[{};]))\s*host\s+([^\s{]+)\s*\{([^{}]*)\}', re.M | re.I)

def parse_dhcp_hosts(filepath, *, strict=True, names=None):
    """Parse ISC dhcpd.hosts file into a list of bindings.
    Format: host HOSTNAME {hardware ethernet MAC; fixed-address IP; ...}
    Also handles commented-out lines (starting with #).
    *names*, in lower case, are the only ones that have to be of that shape. One that
    somebody wrote without an address, or with "deny booting", is kept as it is.
    """
    bindings = []
    if not os.path.exists(filepath):
        return bindings

    # A comment in another encoding stops a save, not a look at the list.
    with open(filepath, 'r', encoding='utf-8', errors='strict' if strict else 'replace') as f:
        content = f.read()

    # ISC allows the two declarations in either order. Never combine fields
    # from different reservations or pick up a commented-out MAC.
    scan, _ = _mask_dhcp_comments(content)
    if strict and re.search(r'(?:^|[;{}])\s*include\b', scan, re.M | re.I):
        raise ValueError('Cannot regenerate dhcpd.hosts with additional reservation includes')
    pattern = DHCP_HOST_PATTERN
    def append_host(match, commented):
        hostname, body = match.groups()
        macs = re.findall(r'(?:^|(?<=;))\s*hardware\s+ethernet\s+([\w:]+)\s*;', body, re.I)
        ips = re.findall(r'(?:^|(?<=;))\s*fixed-address\s+([\d.]+)\s*;', body, re.I)
        if len(macs) != 1 or len(ips) != 1:
            if strict and not commented and (names is None or hostname.lower() in names):
                raise ValueError(f'Cannot safely read DHCP reservation for {hostname}')
            return
        bindings.append({'hostname': hostname, 'mac': macs[0].lower(),
                         'ip': ips[0], 'commented': commented})

    matches = list(pattern.finditer(scan))
    for match in matches:
        append_host(match, False)
    if strict and len(matches) != len(re.findall(r'(?:^|(?<=[{};]))\s*host\s+', scan, re.M | re.I)):
        raise ValueError('Cannot safely read all DHCP host declarations')
    for line in content.splitlines():
        if line.lstrip().startswith('#'):
            match = pattern.match(line.lstrip()[1:])
            if match:
                append_host(match, True)

    return bindings

def has_dhcp_reservation(row):
    """Whether NFA writes a reservation for this row: with name, address and a real MAC."""
    mac, ip = str(row.get('mac') or '').strip(), str(row.get('ip') or '').strip()
    return bool(not row.get('commented') and str(row.get('hostname') or '').strip() and ip and ':' not in ip
                and mac and mac != '-' and 'x' not in mac.lower() and row.get('dhcp', True))


def generate_dhcp_hosts(bindings):
    """Generate a flat ISC dhcpd.hosts from the inventory bindings.

    Only entries with a hostname, a real MAC and an IP are written.  No
    reservation carries network or provisioning options: `host` is ISC's
    innermost scope, so an option set here would beat the subnet the address
    belongs to and keep provisioning a pool whose ZTP URL is empty.
    """
    lines = [
        '# /etc/dhcp/dhcpd.hosts - Generated by NFA',
        '# Reservation options come from the subnet that contains each address.',
        '',
    ]

    skipped = 0
    for b in bindings:
        if not has_dhcp_reservation(b):
            skipped += 1
            continue
        mac, hostname, ip = b['mac'].strip(), b['hostname'].strip(), b['ip'].strip()
        lines.append(
            f'host {hostname} '
            f'{{hardware ethernet {mac}; '
            f'fixed-address {ip}; '
            f'option host-name "{hostname}"; '
            f'option fqdn.hostname "{hostname}";}}'
        )

    return '\n'.join(lines) + '\n', skipped


def _option_of_another_server(body, server):
    """The first option in *body* that the start guard of a container would refuse, or ''."""
    for name, value in re.findall(r'\boption\s+(www-server|default-url|cumulus-provision-url)\s+("[^"]*"|\'[^\']*\'|[^\s;]+)\s*;',
                                  body, re.I):
        value = value.strip('"\'')
        host = value if name.lower() == 'www-server' else urlparse(value).hostname or ''
        try:
            targets = {str(ipaddress.IPv4Address(host))}
        except ValueError:
            try:
                targets = {item[4][0] for item in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)}
            except OSError:
                targets = set()
        if server not in targets:
            return name
    return ''


def foreign_dhcp_hosts(live, bindings, previous=()):
    """What stands in *live* beside the reservations that NFA writes for Inventory.

    A console server or a power strip is no switch: somebody reserved its address
    here by hand, and the next change of any switch deleted it. Returns the text to
    keep, the names that gave way to a reservation of NFA, and *live* without
    comments and without what is kept.
    """
    scan, _ = _mask_dhcp_comments(live)
    written = [row for row in bindings if has_dhcp_reservation(row)]
    earlier = [row for row in previous if has_dhcp_reservation(row)]
    before, now = ({row['hostname'].lower() for row in rows} for rows in (earlier, written))
    macs = {row['mac'].strip().lower() for row in written}
    old_addresses = {row['ip'] for row in earlier}
    addresses = {row['ip']: row['hostname'] for row in written if row['ip'] not in old_addresses}
    groups = [block for block in _iter_dhcp_blocks(scan, 0, len(scan))
              if _dhcp_block_keyword(block[1]).lower() == 'group']
    kept, replaced, rest = [], [], list(scan)
    for match in DHCP_HOST_PATTERN.finditer(scan):
        name, body = match.groups()
        if name.lower() in before:
            continue
        mac = re.search(r'hardware\s+ethernet\s+([\w:]+)', body, re.I)
        if name.lower() in now or (mac and mac[1].lower() in macs):
            replaced.append(name)
            continue
        address = re.search(r'fixed-address\s+([\d.]+)', body, re.I)
        if address and address[1] in addresses:
            raise ValueError(f'{address[1]} is reserved for {name} in dhcpd.hosts. Give '
                             f'{addresses[address[1]]} another address, or remove that reservation first.')
        start = match.end() - len(match[0].lstrip())
        if os.environ.get('NFA_DHCP_MODE', '').strip().lower() == 'host':
            option = _option_of_another_server(live[start:match.end()], os.environ.get('PROVISION_SERVER_IP', '').strip())
            if option:
                raise ValueError(f'{name} in dhcpd.hosts has its own {option}. DHCP in this container '
                                 'does not start with an address of another server. Remove the option first.')
        for _, _, body_start, body_end in groups:
            if body_start <= start < body_end:
                own = re.sub(r'(?<=[{};])[^{};]*\{[^{}]*\}', '', '{' + scan[body_start:body_end])[1:]
                if any(line.strip() and not re.match(
                        r'\s*option\s+(?:domain-name|domain-name-servers|routers|www-server|default-url|cumulus-provision-url)\s',
                        line, re.I) for line in own.split(';')):
                    raise ValueError(f'{name} stands in a group with options of its own in dhcpd.hosts. '
                                     'Write them into its reservation and take it out of the group first.')
        # With the remarks right above it, and one behind it on the same line.
        line_start = live.rfind('\n', 0, start) + 1
        above = re.search(r'(?:^[ \t]*#[^\n]*\n)+\Z', live[:line_start], re.M) if not live[line_start:start].strip() else None
        above = ''.join(line + '\n' for line in (above[0].splitlines() if above else ()) if line.strip() != FOREIGN_DHCP_HEADING)
        behind = re.match(r'[ \t]*#[^\n]*', live[match.end():])
        kept.append(above + live[start:match.end()] + (behind[0].rstrip() if behind else ''))
        rest[start:match.end()] = ' ' * (match.end() - start)
    text = f'\n{FOREIGN_DHCP_HEADING}\n' + '\n'.join(kept) + '\n' if kept else ''
    return text, replaced, ''.join(rest)


def dhcp_hosts_bindings_unlocked(*, with_source=False):
    """Bindings that dhcpd.hosts is regenerated from, inventory.json first.

    Installations that predate inventory.json only have the reservation file
    itself; regenerating from an empty inventory would delete every one of
    them.
    """
    try:
        handle = open(INVENTORY_FILE, 'r', encoding='utf-8')
    except FileNotFoundError:
        # A missing persistent volume target is not a fresh installation.
        if os.path.islink(INVENTORY_FILE):
            raise
        payload = {}
    else:
        with handle:
            payload = json.load(handle)
    # The installer seeds {} on a new installation. Once an operator saves,
    # even an explicitly empty bindings list is authoritative.
    if payload != {}:
        bindings = payload.get('bindings') if isinstance(payload, dict) else None
        if not isinstance(bindings, list) or not all(isinstance(row, dict) for row in bindings):
            raise ValueError('Invalid inventory.json bindings')
        return (bindings, 'inventory') if with_source else bindings
    legacy = [entry for entry in parse_dhcp_hosts(get_dhcp_hosts_path())
              if not entry.get('commented')]
    for entry in legacy:
        entry['dhcp'] = True
    return (legacy, 'dhcpd.hosts') if with_source else legacy

_server_ip_cache = None

def get_server_ip(device_ips=()):
    """The address under which these switches reach this server.

    One that somebody set for ZTP stays: a name, a virtual address or one
    behind NAT is not ours to judge. Of our own addresses it is the one that
    packets to the switches carry. The first one, which the installer puts
    into dhcpd.conf, can belong to a network card that no switch reaches.
    Result is cached for the duration of the request.
    """
    global _server_ip_cache
    if _server_ip_cache is not None:
        return _server_ip_cache

    runtime_ip = os.environ.get('PROVISION_SERVER_IP', '').strip()
    try:
        if runtime_ip:
            _server_ip_cache = str(ipaddress.IPv4Address(runtime_ip))
            return _server_ip_cache
    except ipaddress.AddressValueError:
        pass

    # From dhcpd.conf, else from the existing hosts file
    configured = ''
    for path in (os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf'), get_dhcp_hosts_path()):
        if not configured and os.path.exists(path):
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                m = re.search(r'cumulus-provision-url\s+"https?://([^/]+)/', f.read())
            configured = m.group(1) if m else ''

    own = []
    try:
        own = subprocess.run(
            ['hostname', '-I'], capture_output=True, text=True, timeout=5
        ).stdout.split()
    except Exception:
        pass
    _server_ip_cache = configured or (own[0] if own else '127.0.0.1')
    if _server_ip_cache not in own:
        return _server_ip_cache
    for device_ip in device_ips[:5]:
        try:
            route = subprocess.run(['ip', '-4', 'route', 'get', device_ip],
                                   capture_output=True, text=True, timeout=5).stdout.split()
            towards = route[route.index('src') + 1]
            cards = subprocess.run(['ip', '-4', '-o', 'addr', 'show'],
                                   capture_output=True, text=True, timeout=5).stdout
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            continue
        if towards in own:
            # Another address in the same network, as a cluster has one, serves as well
            found = re.search(rf'\sinet ({re.escape(towards)}/\d+)\s', cards)
            if not found or ipaddress.ip_address(_server_ip_cache) not in ipaddress.ip_network(found[1], strict=False):
                _server_ip_cache = towards
            break
    return _server_ip_cache

def is_valid_server_ref(value):
    from addressing import normalize_server_ref
    try:
        normalize_server_ref(value)
        return True
    except ValueError:
        return False

def action_list_bindings():
    """Load inventory from inventory.json (primary) or dhcpd.hosts (fallback).
    inventory.json is the source of truth — it preserves ALL entries including planned (no MAC).
    dhcpd.hosts only contains active DHCP entries with valid MACs.
    """
    from addressing import normalize_address, address_family

    # Keep all three canonical inventory files stable until the response has
    # been assembled.  The handle intentionally remains live until result_json
    # terminates this short-lived CGI process.
    inventory_read_lock = open(INVENTORY_LOCK_FILE, 'a+')
    fcntl.flock(inventory_read_lock.fileno(), fcntl.LOCK_SH)

    try:
        bindings, source = dhcp_hosts_bindings_unlocked(with_source=True)
    except (OSError, ValueError) as exc:
        error_json(f'Could not load inventory. Reload before editing. {exc}')
    
    # Include the monitored addresses under the same lock and revision.
    # Discover can encounter both addresses of a switch missing from Inventory.
    roles = {}
    monitored = []
    try:
        devices_file = os.path.join(NFA_DIR, 'devices.yaml')
        if os.path.exists(devices_file):
            from parse_devices import load_provision_devices
            _, rows = load_provision_devices(devices_file)
            for ip, _, hostname, role in rows:
                monitored.append({'ip': ip, 'hostname': hostname})
                if role:
                    roles[hostname] = role
    except (OSError, ValueError) as exc:
        error_json(f'Could not load monitored devices: {exc}')

    # Load discovery cache for serial numbers
    disc_cache = {}
    try:
        if os.path.exists(DISCOVERY_CACHE_FILE):
            with open(DISCOVERY_CACHE_FILE, 'r') as f:
                cdata = json.load(f)
            for entry in cdata.get('entries', []):
                if entry.get('ip'):
                    try:
                        disc_cache[normalize_address(entry['ip'])] = entry
                    except ValueError:
                        continue
    except Exception:
        pass
    
    # Enrich each binding
    for b in bindings:
        try:
            b['ip'] = normalize_address(str(b.get('ip', '')))
            if address_family(b['ip']) == 6:
                b['dhcp'] = False
        except ValueError:
            pass
        is_placeholder = 'x' in b.get('mac', '').lower() or b.get('mac', '') in ('', '-')
        # Show '-' instead of xx:xx:xx in UI
        if 'x' in b.get('mac', '').lower():
            b['mac'] = '-'
        disc = disc_cache.get(b['ip'], {})
        
        # A static management address is monitorable without a learned MAC.
        # Reachability is independent of monitoring eligibility on IPv4 and IPv6.
        needs_dhcp = b.get('dhcp', True)
        if b.get('commented') or not b.get('ip') or (is_placeholder and needs_dhcp):
            b['inv_status'] = 'planned'
        elif disc.get('device_type') == 'not_provisioned':
            b['inv_status'] = 'discovered'
        else:
            b['inv_status'] = 'active'
        
        # Only overwrite role from devices.yaml if binding has no role yet
        if not b.get('role'):
            b['role'] = roles.get(b['hostname'], '')
        # The cache can describe a previous occupant. Apply the same current
        # identity check to the saved serial and the Base Config badge.
        verified = (disc.get('identity_verified') is True
                    and disc.get('mac_status') != 'mismatch'
                    and evaluate_device_identity(
                        b, disc.get('discovered_mac'), disc.get('serial'))[0])
        b['serial'] = normalize_identity_serial(b.get('serial'))
        if not b['serial']:
            b['serial'] = normalize_identity_serial(disc.get('serial')) if verified else ''
        # DHCP flag: default True for backward compat (existing entries without flag)
        if 'dhcp' not in b:
            b['dhcp'] = True
        # Base config status from discovery cache
        b['base_config'] = verified and disc.get('post_provision') in ('already', 'deployed')
    
    result_json({"success": True, "bindings": bindings, "source": source,
                 "monitored": monitored, "revision": inventory_revision()})


def render_inventory_devices_yaml(bindings, *, plan_missing_mac=True, previous=()):
    """Render the existing grouped Inventory Export format without writing."""
    from addressing import address_sort_key
    devices_file = os.path.join(NFA_DIR, 'devices.yaml')
    defaults_username = 'cumulus'
    endpoint_hosts = []
    inactive_users = {}
    overrides = {}
    if os.path.exists(devices_file):
        import yaml
        from parse_devices import inventory_ssh_users
        with open(devices_file, 'r') as handle:
            existing = yaml.safe_load(handle) or {}
        inactive_users, restored = inventory_ssh_users(
            existing, bindings, previous, plan_missing_mac=plan_missing_mac)
        overrides.update({name: {'username': user} for name, user in restored.items()})
        defaults = existing.get('defaults', {})
        if isinstance(defaults, dict) and defaults.get('username'):
            defaults_username = defaults['username']
        existing_endpoints = existing.get('endpoint_hosts', [])
        if isinstance(existing_endpoints, list):
            endpoint_hosts = existing_endpoints
        # Keep device-specific SSH settings by name, never by a recycled address.
        for key, row in (existing.get('devices', existing) or {}).items():
            if key in ('defaults', 'endpoint_hosts') or not isinstance(row, dict):
                continue
            name = str(row.get('hostname') or '').strip().rstrip('.').casefold()
            if name:
                overrides.setdefault(name, {}).update(
                    {k: v for k, v in row.items() if k not in ('hostname', 'role')})

    from collections import defaultdict
    groups = defaultdict(list)
    for binding in bindings:
        hostname = binding.get('hostname', '').strip()
        ip = binding.get('ip', '').strip()
        if not hostname or not ip:
            continue
        role = binding.get('role', '').strip()
        has_mac = bool(
            binding.get('mac') and binding.get('mac') != '-' and
            'x' not in binding.get('mac', '').lower()
        )
        planned = bool(
            binding.get('inv_status') == 'planned' or
            (plan_missing_mac and binding.get('dhcp', True) and not has_mac)
        )
        groups[role or 'ungrouped'].append({
            'hostname': hostname,
            'ip': ip,
            'role': role,
            'planned': planned,
            'ip_num': address_sort_key(ip),
        })

    lines = [
        '# devices.yaml — Auto-generated from Provision Inventory',
        f'# Generated: {time.strftime("%Y-%m-%d %H:%M:%S")}',
        '#', '', 'defaults:', f'  username: {json.dumps(defaults_username)}', '',
        'devices:',
    ]
    active_count = 0
    planned_count = 0
    for role in sorted(groups):
        lines.extend(('', f'  # {role}'))
        for entry in sorted(groups[role], key=lambda item: item['ip_num']):
            suffix = f" @{entry['role']}" if entry['role'] else ''
            if entry['planned']:
                key = json.dumps(entry['ip']) if ':' in entry['ip'] else entry['ip']
                lines.append(f"#  {key}: {entry['hostname']}{suffix}")
                planned_count += 1
            else:
                key = json.dumps(entry['ip']) if ':' in entry['ip'] else entry['ip']
                value = entry['hostname'] + suffix if suffix else json.dumps(entry['hostname'])
                settings = overrides.get(entry['hostname'].rstrip('.').casefold())
                if settings:
                    device = dict(settings, hostname=entry['hostname'])
                    if suffix:
                        device['role'] = entry['role']
                    lines.append(f"  {key}:")
                    lines.extend('    ' + line for line in yaml.safe_dump(
                        device, sort_keys=False, allow_unicode=True).splitlines())
                else:
                    lines.append(f"  {key}: {value}")
                active_count += 1
    if active_count == 0:
        # Comment-only output would safe_load as devices: null and crash
        # every consumer that iterates the map; keep it an empty dict.
        lines[lines.index('devices:')] = 'devices: {}'
    if inactive_users:
        lines.extend(yaml.safe_dump({'inactive_ssh_users': inactive_users}, sort_keys=False).splitlines())
    if endpoint_hosts:
        lines.extend(('', 'endpoint_hosts:'))
        for endpoint in endpoint_hosts:
            lines.append(f'- {json.dumps(endpoint)}')
    lines.append('')
    content = '\n'.join(lines)
    import yaml as verify_yaml
    verify_yaml.safe_load(content)
    return content, active_count, planned_count

def _action_save_bindings_locked():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    
    try:
        bindings = normalize_inventory_bindings(data.get('bindings') if isinstance(data, dict) else None)
    except ValueError as exc:
        error_json(str(exc))
    sync_devices = data.get('sync_devices', False)
    rebuild_devices = data.get('rebuild_devices', False)
    for key in ('sync_devices', 'rebuild_devices', 'restart_dhcp'):
        if key in data and not isinstance(data[key], bool):
            error_json(f'{key} must be true or false')
    remove_devices = data.get('remove_devices', [])  # hostnames to remove from devices.yaml
    do_restart = data.get('restart_dhcp', True)  # default True for backward compat
    client_revision = str(data.get('revision', '')).strip()

    # Hold the canonical inventory lock before reading dhcpd.hosts or
    # devices.yaml to build candidates.  This prevents DHCP Save from changing
    # either input between render/validation and commit.
    with open(INVENTORY_LOCK_FILE, 'a+') as inventory_lock:
        try:
            os.chmod(INVENTORY_LOCK_FILE, 0o664)
        except OSError:
            pass
        # Bounded in production; standalone test extraction runs this function
        # without the helper against an uncontended lock, where plain flock is
        # equivalent.
        if 'flock_inventory_exclusive' in globals():
            flock_inventory_exclusive(inventory_lock)
        else:
            fcntl.flock(inventory_lock.fileno(), fcntl.LOCK_EX)
        initial_revision = inventory_revision()
        if client_revision and client_revision != initial_revision:
            result_json({'success': False, 'error_code': 'inventory_conflict',
                         'error': 'Inventory changed on the server. Reload before saving.',
                         'revision': initial_revision})
        try:
            previous_bindings, inventory_source = dhcp_hosts_bindings_unlocked(with_source=True)
        except (OSError, ValueError) as exc:
            error_json(f'Could not read the previous inventory. Nothing was saved. {exc}')
        # A new name or serial number has to agree with the ZTP files. A row
        # this save leaves alone does not: an older mapping or config file
        # must not block every other change.
        def identity(row):
            return (normalize_identity_serial(row.get('serial')).casefold(), row.get('hostname'))
        known = {identity(r) for r in previous_bindings if not r.get('commented')}
        changed = [r for r in bindings if not r.get('commented') and identity(r) not in known]
        if changed:
            try:
                mappings = read_serial_mapping()['mappings']
            except (OSError, ValueError) as exc:
                error_json(f'Could not verify the ZTP serial mapping. Nothing was saved. {exc}')
            check_serial_inventory(mappings, changed)
            # A case-insensitive match establishes device identity, but ZTP
            # downloads a case-sensitive filename. Check the existing artifact
            # before Inventory can make both spellings impossible to upload.
            try:
                config_index = generated_config_index()
                known_names = {name for _, name in known}
                names = {r['hostname'].rstrip('.').lower(): r['hostname']
                         for r in changed if r['hostname'] not in known_names}
                mapped = {r['hostname'].rstrip('.').lower(): r['hostname'] for r in mappings}
                for key in names.keys() & config_index.keys():
                    check_generated_config_name(min(config_index[key]), config_index, (mapped, names))
            except (OSError, ValueError) as exc:
                result_json({'success': False, 'error_code': 'config_conflict',
                             'error': f'Inventory was not saved. {exc}'})
        filepath = get_dhcp_hosts_path()
        content, skipped = generate_dhcp_hosts(bindings)
        previous_content, _ = generate_dhcp_hosts(previous_bindings)
        # Compare reservations independent of row order; preserve the live DHCP
        # file (including hand-maintained comments/options) for management edits.
        change_dhcp = sorted(content.splitlines()) != sorted(previous_content.splitlines())
        # A planned IPv4 row can claim an address before a MAC is known.
        # Validate that claim even when there is no reservation file to write.
        def claims(rows):
            return {row['ip'] for row in rows
                    if row.get('ip') and ':' not in row['ip'] and row.get('dhcp', True)}
        new_claims = claims(bindings) - claims(previous_bindings)
        try:
            with open(filepath, 'r') as current_hosts:
                live_hosts = current_hosts.read()
        except FileNotFoundError:
            live_hosts = ''
        except (OSError, ValueError) as exc:
            error_json(f'Could not read {filepath}. Nothing was saved. {exc}')
        try:
            others, replaced, own_scan = foreign_dhcp_hosts(live_hosts, bindings, previous_bindings)
        except ValueError as exc:
            error_json(f'Inventory was not saved. {exc}')
        content += others
        change_dhcp = change_dhcp or bool(replaced)
        written = len(bindings) - skipped
        # An unchanged inventory does not prove that its projection survived
        # on disk. Compare the live reservations as well. Leave comments and
        # local options alone when they still describe the same bindings.
        if (not change_dhcp and written and live_hosts != content
                and os.path.exists(os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf'))):
            try:
                expected_names = {row['hostname'] for row in bindings if has_dhcp_reservation(row)}
                actual, _ = generate_dhcp_hosts([row for row in parse_dhcp_hosts(
                    filepath, names={name.lower() for name in expected_names})
                    if row['hostname'] in expected_names])
                actual += others
                grouped = re.search(r'(?:^|[;{}])\s*group\s*\{', own_scan, re.M | re.I)
                change_dhcp = bool(grouped) or sorted(actual.splitlines()) != sorted(content.splitlines())
                if not change_dhcp:
                    # A legacy per-host URL overrides even a deliberately
                    # non-provisioning pool. Drop only those statements if
                    # all reservations already match, preserving local edits.
                    overrides = re.compile(
                        r'(?:\A|(?<=[;{}]))\s*(option\s+(?:www-server|default-url|'
                        r'cumulus-provision-url|onie\.(?:installer_url|updater_url))\s+[^;{}]*;)',
                        re.I)
                    pieces, offset = [], 0
                    for match in overrides.finditer(own_scan):
                        pieces.append(live_hosts[offset:match.start(1)])
                        offset = match.end(1)
                    if pieces:
                        content = ''.join(pieces) + live_hosts[offset:]
                        change_dhcp = True
            except (OSError, ValueError) as exc:
                error_json(f'Could not verify live DHCP reservations. Nothing was saved. {exc}')
        dhcp_changed = change_dhcp and live_hosts != content
        do_restart = do_restart and change_dhcp
        if sync_devices and not rebuild_devices:
            take_monitored_roles(bindings, previous_bindings)
        # Static management addresses are monitored without a reservation.
        planned = sum(row['inv_status'] == 'planned' for row in bindings)
        active = len(bindings) - planned
        inv_data = {'bindings': bindings, 'timestamp': time.time()}
        inv_content = json.dumps(inv_data, indent=2) + '\n'
        # Round-trip before entering the transaction.
        json.loads(inv_content)

        devices_file = os.path.join(NFA_DIR, 'devices.yaml')
        devices_content = None
        devices_msg = ''
        rebuilt_active = None
        rebuilt_planned = None
        if rebuild_devices:
            if remove_devices:
                error_json('remove_devices cannot be combined with rebuild_devices')
            if not os.path.exists(devices_file):
                error_json('devices.yaml not found; inventory was not changed')
            devices_content, rebuilt_active, rebuilt_planned = \
                render_inventory_devices_yaml(bindings, previous=previous_bindings)
            devices_msg = (
                f'devices.yaml rebuilt: {rebuilt_active} active, '
                f'{rebuilt_planned} planned (commented).'
            )
        elif sync_devices or remove_devices:
            if not isinstance(remove_devices, list) or not all(isinstance(x, str) for x in remove_devices):
                error_json('remove_devices must be a list of hostnames')
            if os.path.exists(devices_file):
                try:
                    # Only a row in the locked, previous inventory can supply the
                    # source of a move. An edit of a new, unsaved row has no source.
                    prior = {row.get('hostname'): row for row in previous_bindings}
                    moves = {}
                    for raw, binding in zip(data.get('bindings', []), bindings):
                        source = raw.get('renamed_from')
                        if source and isinstance(source, str) and source in prior:
                            moves[binding['hostname']] = prior[source]
                    devices_content, devices_msg = sync_bindings_to_devices_yaml(
                        bindings, remove_devices, write=False, moves=moves,
                        previous=previous_bindings, legacy=inventory_source == 'dhcpd.hosts',
                    )
                except ValueError as exc:
                    result_json({'success': False, 'error': str(exc),
                                 'differences': getattr(exc, 'differences', [])})
            else:
                error_json('devices.yaml not found; inventory was not changed')

        # A renamed switch keeps its handover state and its BMC mappings. It was back in
        # Commissioning, out of the reports of those who had taken it over, and nobody
        # checked its BMC ports any more.
        followers = []
        known_names = {row.get('hostname') for row in previous_bindings}
        renames = {raw['renamed_from']: row['hostname']
                   for raw, row in zip(data.get('bindings', []), bindings)
                   if isinstance(raw.get('renamed_from'), str)
                   and raw['renamed_from'] in known_names - {row['hostname']}}
        for name, module in (('tracking.yaml', 'tracking_config'), ('bmc.yaml', 'bmc_config')) if renames else ():
            try:
                text = __import__(module).rename_switches(os.path.join(NFA_DIR, name), renames)
            except Exception as exc:
                # Each has a page that shows its own error. It is no reason to refuse this save.
                print(f'{name} does not follow the new names: {exc}', file=sys.stderr)
                continue
            if text is not None:
                followers.append((os.path.join(NFA_DIR, name), text))

        restart_ok = None
        restart_msg = ''
        rollback_performed = False
        paths = [INVENTORY_FILE] + ([filepath] if change_dhcp else [])
        if devices_content is not None:
            paths.append(devices_file)

        current_revision = inventory_revision()
        # Callers that omit 'revision' opt out of the client-side conflict check
        # (legacy API behavior); the initial-vs-current server check still applies.
        if current_revision != initial_revision:
            result_json({
                'success': False,
                'error_code': 'inventory_conflict',
                'error': 'Inventory changed on the server. Reload before saving.',
                'revision': current_revision,
            })

        if devices_content is not None:
            try:
                from parse_devices import validate_inventory_candidate
                validate_inventory_candidate(devices_content, NFA_DIR)
            except (ImportError, OSError, ValueError) as exc:
                result_json({'success': False, 'error': str(exc),
                             'rollback_performed': False})

        # A reservation outside every pool is not a syntax error: dhcpd parses
        # it and then silently never serves it.  Judge the final state against
        # the pools that are live right now, exactly as DHCP Config Save judges
        # a new pool set against the inventory that is live right now.
        if change_dhcp or new_claims:
            # Inventory never writes that file: what the DHCP page could not write again may stand in it.
            live_pools, live_pools_error = read_live_dhcp_pools(editable=False)
            if live_pools_error:
                result_json({'success': False, 'error': live_pools_error,
                             'rollback_performed': False})
            pool_errors = validate_bindings_against_pools(bindings, live_pools)
            if pool_errors:
                result_json({'success': False, 'error': ' '.join(pool_errors),
                             'rollback_performed': False})

        if change_dhcp:
            # Validate the generated reservation file against the live DHCP config
            # before changing any inventory file.
            try:
                if dhcp_changed and inventory_source == 'inventory':
                    # The JSON projection cannot represent nested includes.
                    parse_dhcp_hosts(filepath, names=set())
                validate_dhcp_hosts_candidate(content, filepath)
            except Exception as exc:
                result_json({'success': False, 'error': str(exc),
                             'rollback_performed': False})
        was_running = dhcp_is_running() if do_restart else None
        service_before = (
            'running' if was_running else 'stopped'
        ) if do_restart else None
        candidates = [
            (INVENTORY_FILE, inv_content, 0o664),
        ]
        if change_dhcp:
            candidates.append((filepath, content, 0o664))
        if devices_content is not None:
            candidates.append((devices_file, devices_content, 0o664))
        candidates += [(path, text, 0o664) for path, text in followers]
        journal = None
        try:
            journal = begin_provision_transaction(
                'inventory-save', candidates, service_before,
                'running' if do_restart else None,
            )
            mark_provision_transaction(journal, 'activating')
            atomic_write_text(INVENTORY_FILE, inv_content, 0o664)
            if change_dhcp:
                atomic_write_text(filepath, content, 0o664)
            if devices_content is not None:
                atomic_write_text(devices_file, devices_content, 0o664)
            for path, text in followers:
                atomic_write_text(path, text, 0o664)
            sync_provision_transaction_targets(journal)
            if do_restart:
                restart_ok, restart_msg = restart_dhcp()
                if not restart_ok:
                    raise RuntimeError('DHCP restart failed: ' + restart_msg)
            mark_provision_transaction(journal, 'committed')
            _clear_provision_transaction()
        except Exception as exc:
            detail = str(exc)
            if journal and journal.get('phase') == 'committed':
                detail += '; data was committed but transaction cleanup is pending'
            elif journal:
                try:
                    problem = rollback_provision_transaction(journal)
                    rollback_performed = True
                    detail += '. ' + problem if problem else ''
                except Exception as restore_exc:
                    detail += '; rollback pending recovery: ' + str(restore_exc)
            result_json({
                'success': False,
                'error': detail,
                'rollback_performed': rollback_performed,
            })

        new_revision = inventory_revision()

    result_json({
        "success": True,
        "message": (f"Inventory saved ({active} active, {planned} planned). "
                    f"{written} DHCP reservation{'s' if written != 1 else ''}. "
                    + (f"Replaced in dhcpd.hosts: {', '.join(replaced)}. " if replaced else '')
                    + devices_msg).strip(),
        "dhcp_restart": restart_ok,
        "dhcp_changed": dhcp_changed,
        "replaced": replaced,
        "dhcp_message": restart_msg,
        "written": written,
        "skipped": skipped,
        "active": rebuilt_active if rebuild_devices else active,
        "planned": rebuilt_planned if rebuild_devices else planned,
        "revision": new_revision,
        "rollback_performed": rollback_performed,
    })


def action_save_bindings():
    """Serialize Inventory saves that also request a DHCP restart."""
    try:
        payload = json.loads(POST_DATA)
    except Exception:
        return _action_save_bindings_locked()
    if isinstance(payload, dict) and payload.get('restart_dhcp', True):
        return run_with_dhcp_operation_lock(_action_save_bindings_locked)
    return _action_save_bindings_locked()

def take_monitored_roles(bindings, previous):
    """Give a new row without a role the one that devices.yaml has for this switch.

    devices.yaml can come from an address plan with roles, and Inventory from the list of a
    supplier, which has none: that is no disagreement.
    """
    def key(name):
        return str(name or '').rstrip('.').casefold()
    known = {key(row.get('hostname')) for row in previous}
    new = [row for row in bindings if not row.get('role') and key(row.get('hostname')) not in known]
    if not new:
        return
    from parse_devices import get_all_devices, load_devices_yaml
    try:
        roles = {key(hostname): role for _ip, _user, hostname, role in
                 get_all_devices(load_devices_yaml(os.path.join(NFA_DIR, 'devices.yaml')))}
    except (SystemExit, OSError, ValueError):
        return      # said where the file is written
    for row in new:
        row['role'] = str(roles.get(key(row.get('hostname'))) or '').strip().lower()


def sync_bindings_to_devices_yaml(bindings, remove_hostnames, write=True, *, moves=None,
                                 previous=None, role_only=False, legacy=False):
    """Sync inventory bindings to devices.yaml.
    - Add/update DHCP devices with a MAC and static devices with hostname + IP
    - Remove devices listed in remove_hostnames
    - Preserves existing comments and structure using ruamel.yaml
    """
    import copy
    from addressing import normalize_address, address_family
    devices_file = os.path.join(NFA_DIR, 'devices.yaml')
    if not os.path.exists(devices_file):
        return 'devices.yaml not found'
    
    try:
        from ruamel.yaml import YAML
        yaml = YAML()
        yaml.preserve_quotes = True
        with open(devices_file, 'r') as f:
            ddata = yaml.load(f)
    except ImportError:
        import yaml as pyyaml
        with open(devices_file, 'r') as f:
            ddata = pyyaml.safe_load(f)
        yaml = None

    # Collectors require a devices mapping. Upgrade a flat file on explicit
    # save, retaining settings at the root and moving only the device rows.
    if ddata is None:
        ddata = {}
    if not isinstance(ddata, dict):
        raise ValueError('devices.yaml must contain a mapping')
    if 'devices' not in ddata:
        devices = copy.deepcopy(ddata)
        if hasattr(devices, 'ca'):
            devices.ca.comment = None
        for key in list(ddata):
            # Only literal address keys identify legacy device rows. Treat
            # other top-level values as settings, never as new SSH targets.
            if address_family(str(key)):
                del ddata[key]
            else:
                del devices[key]
        ddata['devices'] = devices
    elif ddata['devices'] is None:
        ddata['devices'] = {}
    devices = ddata['devices']
    if not isinstance(devices, dict):
        raise ValueError("devices.yaml 'devices' must be a mapping")
    added = 0
    updated = 0
    removed = 0
    
    # Build IP→hostname map from current devices.yaml
    ip_to_key = {}
    hostname_to_key = {}
    monitored_roles = {}
    def host_key(value):
        return str(value).strip().rstrip('.').casefold()
    for key, info in list(devices.items()):
        if key in ('defaults', 'endpoint_hosts'):
            continue
        if isinstance(info, str):
            m = re.match(r'^(.+?)\s+@([A-Za-z0-9_.-]+)$', info.strip())
            h = m.group(1).strip() if m else info.strip()
            monitored_roles[key] = m.group(2).lower() if m else ''
        elif isinstance(info, dict):
            h = info.get('hostname', str(key))
            monitored_roles[key] = str(info.get('role') or '').strip().lower()
        else:
            h = str(key)
        try:
            normalized_key = normalize_address(str(key), allow_hostname=True)
        except ValueError:
            normalized_key = str(key)
        if normalized_key in ip_to_key:
            raise ValueError(f'Duplicate address in devices.yaml: {normalized_key}')
        ip_to_key[normalized_key] = key
        hostname_to_key[host_key(h)] = key

    # A revision identifies both files, but does not prove that the two
    # projections still agree after a separate IPAM Apply. Resolve the old
    # row before deciding to retire, move, or update any monitored device.
    prior = {host_key(row.get('hostname')): row for row in previous or ()}
    # Every disagreement is reported in one answer, not one per save:
    # hostname -> (value in Inventory, value in devices.yaml)
    differences = {}

    def role_name(value):
        return f'role {value}' if value else 'no role'

    def source_key(name, ip=None, role=None, moved=True):
        move = (moves or {}).get(name) if moved else None
        old = move or prior.get(host_key(name))
        existing = hostname_to_key.get(host_key(old['hostname'] if old else name))
        if previous is None and not move:
            # Only dedicated role edits have no previous inventory snapshot.
            return existing
        previous_ip = normalize_address(old['ip']) if old and old.get('ip') else None
        previous_role = str((old or {}).get('role') or '').strip().lower()
        active = bool(previous_ip and not old.get('commented') and
                      (not old.get('dhcp', True) or re.fullmatch(
                          r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}', old.get('mac', ''), re.I)))
        if existing is None:
            # A legacy reservation may never have been monitored. It can
            # initialize a missing device but cannot move an unrelated one.
            # A role edit does not authorize re-adding a removed monitored address.
            conflict = not legacy and active and ip == previous_ip
            values = previous_ip, ''
        elif not active:
            # A new or planned row never owned an independent device.
            conflict = (existing != ip_to_key.get(ip) or
                        monitored_roles.get(existing) not in ('', role))
            if existing != ip_to_key.get(ip):
                values = ip or 'not active', existing
            else:
                values = role_name(role), role_name(monitored_roles.get(existing))
        else:
            # Explicitly adopting an IPAM address or role resolves that field.
            valid_addresses = {ip_to_key.get(previous_ip)}
            if not move and ip:
                valid_addresses.add(ip_to_key.get(ip))
            # A rename may deliberately clear an existing role. Renaming
            # alone must never reapply an earlier role over an IPAM change.
            clear_role = move and role == '' and previous_role
            conflict = (existing not in valid_addresses or
                        (not legacy and not clear_role and
                         monitored_roles.get(existing) not in (previous_role, role)))
            if existing not in valid_addresses:
                values = previous_ip, existing
            else:
                values = role_name(previous_role), role_name(monitored_roles.get(existing))
        if conflict:
            differences[name] = values
            return None
        return existing
    
    # Resolve every source before changing keys. Reading from the dictionary
    # while moving entries loses hosts (and their SSH overrides) on IP swaps
    # or cycles. Deep copies also keep YAML aliases from sharing mutations.
    original_devices = copy.deepcopy(devices)
    restored_users = {}
    if not role_only:
        from parse_devices import inventory_ssh_users
        inactive_users, restored_users = inventory_ssh_users(
            ddata, bindings, previous, moves=moves)
        if inactive_users:
            if yaml:
                from parse_devices import quote_inventory_scalar
                inactive_users = {
                    quote_inventory_scalar(name): {k: quote_inventory_scalar(v) for k, v in record.items()}
                    for name, record in inactive_users.items()
                }
            ddata['inactive_ssh_users'] = inactive_users
        else:
            ddata.pop('inactive_ssh_users', None)
    removed_keys = set()
    for h in remove_hostnames:
        # A spare may take over this very name in the same save.
        key = source_key(h, moved=False)
        if key is not None and key in devices and key not in removed_keys:
            removed_keys.add(key)
            removed += 1

    # Add/update complete bindings. Static devices do not require a MAC.
    complete_bindings = []
    for b in bindings:
        hostname = b.get('hostname', '').strip()
        ip = b.get('ip', '').strip()
        mac = b.get('mac', '').strip()
        role = b.get('role', '').strip().lower()
        if role_only:
            named = source_key(hostname)
            if hostname in differences:
                continue
            if named is not None:
                current = normalize_address(str(named), allow_hostname=True)
                if ip and current != ip:
                    raise ValueError('Monitored hostname and address do not match')
                ip = current
            elif not ip:
                raise ValueError(f'Device {hostname} not found in devices.yaml')
        # A static management address is monitorable without a MAC, unless the
        # operator explicitly left the row commented. Also reconcile files
        # written by earlier versions that activated such a row on Save.
        has_mac = bool(mac and mac != '-' and 'x' not in mac.lower())
        if b.get('commented') is True or not ip or (b.get('dhcp', True) and not has_mac):
            # A formerly monitored row can become planned during a move.
            # Retire its old key, never the device at the proposed address.
            key = source_key(hostname)
            if key is not None and key not in removed_keys:
                removed_keys.add(key)
                removed += 1
            continue

        if not hostname:
            continue
        complete_bindings.append((hostname, ip, role))

    changes = []
    source_keys = set()
    target_ips = set()
    for hostname, ip, role in complete_bindings:
        existing_key = source_key(hostname, ip, role)
        if hostname in differences:
            continue
        if existing_key in removed_keys:
            existing_key = None
        # A same-IP rename must identify its previous inventory row via
        # renamed_from. An IP alone never transfers SSH settings.
        if ip in target_ips or (existing_key is not None and existing_key in source_keys):
            raise ValueError('Multiple bindings refer to the same devices.yaml entry')
        target_ips.add(ip)
        if existing_key is not None:
            source_keys.add(existing_key)
            updated += 1
        else:
            added += 1
        changes.append((existing_key, hostname, ip, role))

    if differences:
        told = [f"{name}: {mine} in Inventory, {theirs or 'not'} in devices.yaml"
                for name, (mine, theirs) in differences.items()]
        error = ValueError(
            f"{len(told)} device{' differs' if len(told) == 1 else 's differ'} between Inventory and "
            f"devices.yaml. {'; '.join(told)}. Review IPAM changes, reconcile these bindings or "
            'explicitly rebuild devices.yaml.')
        error.differences = [{'hostname': name, 'inventory': mine, 'devices_yaml': str(theirs)}
                             for name, (mine, theirs) in differences.items()]
        raise error

    # Do not overwrite an unrelated monitored host that was neither moved
    # nor explicitly removed by this save.
    for _, _, ip, _ in changes:
        occupied_key = ip_to_key.get(ip)
        if (occupied_key is not None and occupied_key not in source_keys
                and occupied_key not in removed_keys):
            raise ValueError(f'IP {ip} is already used in devices.yaml; move or remove that device first')

    # Keep in-place entries in position, including their YAML comments.
    moved_keys = {source for source, _, ip, _ in changes
                  if source is not None and str(source) != ip}
    for key in removed_keys | moved_keys:
        devices.pop(key, None)
    for existing_key, hostname, ip, role in changes:
        info = copy.deepcopy(original_devices.get(existing_key))
        if host_key(hostname) in restored_users:
            user = restored_users[host_key(hostname)]
            if yaml:
                from parse_devices import quote_inventory_scalar
                user = quote_inventory_scalar(user)
            if not isinstance(info, dict):
                info = {}
            info.setdefault('username', user)
        if yaml:
            from parse_devices import quote_inventory_scalar
            hostname = quote_inventory_scalar(hostname)
            role = quote_inventory_scalar(role) if role else role
        if isinstance(info, dict):
            info['hostname'] = hostname
            if role:
                info['role'] = role
            else:
                info.pop('role', None)
            devices[ip] = info
        else:
            devices[ip] = f"{hostname} @{role}" if role else hostname

    parts = []
    if added: parts.append(f'{added} added')
    if updated: parts.append(f'{updated} updated')
    if removed: parts.append(f'{removed} removed')
    message = f"devices.yaml: {', '.join(parts)}." if parts else ''
    output = io.StringIO()
    if yaml and hasattr(yaml, 'dump'):
        yaml.dump(ddata, output)
    else:
        import yaml as pyyaml
        pyyaml.safe_dump(ddata, output, default_flow_style=False,
                         allow_unicode=True, sort_keys=False)
    rendered = output.getvalue()
    # Parse the rendered result before it can replace the live inventory.
    import yaml as verify_yaml
    verify_yaml.safe_load(rendered)
    if not write:
        return rendered, message
    from parse_devices import validate_inventory_candidate
    validate_inventory_candidate(rendered, NFA_DIR)
    atomic_write_text(devices_file, rendered, 0o664)
    return message


def _stage_validation_file(path, content):
    """Write a validation stand-in, escalating only when the dir is root-owned."""
    try:
        with open(path, 'w') as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(path, 0o644)
        return
    except PermissionError:
        pass
    result = subprocess.run(['sudo', 'tee', path], input=content,
                            capture_output=True, text=True, timeout=5)
    if result.returncode != 0:
        # Almost always an installation that predates the grant for this exact
        # path, so name the entry the operator has to restore.
        message = (
            f'Could not stage the DHCP validation candidate at {path}: the '
            f'sudoers grant on this host is missing "/usr/bin/tee {path}" '
            'in /etc/sudoers.d/www-data-provision. Re-run install.sh, or add '
            'that one entry, and save again.'
        )
        detail = (result.stderr or result.stdout or '').strip().splitlines()
        if detail:
            message += f' (sudo said: {detail[-1].strip()[:200]})'
        raise RuntimeError(message)
    subprocess.run(['sudo', 'chmod', '644', path],
                   capture_output=True, text=True, timeout=5)


def _discard_validation_file(path):
    try:
        os.unlink(path)
        return
    except FileNotFoundError:
        return
    except PermissionError:
        pass
    subprocess.run(['sudo', 'rm', '-f', path],
                   capture_output=True, text=True, timeout=5)


def validate_dhcp_config_candidate(conf_content, hosts_content=None,
                                   live_hosts_path=None, require_binary=True):
    """Syntax-check a complete DHCP candidate without touching live files."""
    include = None
    if hosts_content is not None and live_hosts_path:
        # Use the masked copy solely for offsets. Preserve comments and
        # quoted text in the actual candidate, including the live include.
        scan, _ = _mask_dhcp_comments(conf_content)
        matches = list(re.finditer(
            r'(?:^|(?<=[;{}]))\s*(include\s+"' + re.escape(live_hosts_path) + r'"\s*;)',
            scan))
        if not matches:
            raise RuntimeError('DHCP config does not include the managed hosts file. Add this line to it: '
                               f'include "{live_hosts_path}";')
        if len(matches) != 1:
            raise RuntimeError('DHCP config includes the managed hosts file multiple times')
        include = matches[0].span(1)
    docker_mode = os.environ.get('NFA_DHCP_MODE', '').strip().lower()
    if docker_mode in ('disabled', 'host'):
        dhcpd = '/usr/sbin/dhcpd'
    else:
        dhcpd = shutil.which('dhcpd') or '/usr/sbin/dhcpd'
    if not os.path.exists(dhcpd):
        if require_binary:
            raise RuntimeError('dhcpd executable is not installed')
        return
    # dhcpd is AppArmor-confined on Debian/Ubuntu and may only read a small
    # set of paths, /tmp not among them: a candidate parked there is refused
    # on permissions before its syntax is judged. Stage beside the live
    # configuration instead (same approach as install.sh validate_dhcp_candidate).
    conf_dir = os.path.dirname(
        os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf')
    ) or '/etc/dhcp'
    staged_conf = os.path.join(conf_dir, DHCP_VALIDATION_CONF_NAME)
    staged_hosts = os.path.join(conf_dir, DHCP_VALIDATION_HOSTS_NAME)
    # Fixed names are what makes the sudoers grant narrow, so hold the lock
    # across staging, dhcpd -t and cleanup: without it two concurrent saves
    # would judge each other's candidate.
    with dhcp_validation_lock():
        try:
            rendered = conf_content
            if include is not None:
                _stage_validation_file(staged_hosts, hosts_content)
                start, end = include
                rendered = conf_content[:start] + f'include "{staged_hosts}";' + conf_content[end:]
            _stage_validation_file(staged_conf, rendered)
            result = subprocess.run([dhcpd, '-t', '-cf', staged_conf],
                                    capture_output=True, text=True, timeout=20)
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or 'dhcpd validation failed').strip()
                detail = detail.replace(staged_conf, 'dhcpd.conf (candidate)')
                detail = detail.replace(staged_hosts, 'dhcpd.hosts (candidate)')
                raise RuntimeError('DHCP validation failed: ' + detail[:500])
        finally:
            _discard_validation_file(staged_conf)
            _discard_validation_file(staged_hosts)


def validate_dhcp_hosts_candidate(hosts_content, live_hosts_path):
    conf_path = os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf')
    if not os.path.exists(conf_path):
        return
    conf_content = read_dhcp_conf_text()
    if is_packaged_dhcp_sample(conf_content):
        return
    validate_dhcp_config_candidate(conf_content, hosts_content,
                                   live_hosts_path, require_binary=False)


def dhcp_is_running():
    try:
        for svc in ('isc-dhcp-server', 'dhcpd'):
            result = subprocess.run(['systemctl', 'is-active', svc],
                                    capture_output=True, text=True, timeout=5)
            if result.returncode == 0 and result.stdout.strip() == 'active':
                return True
    except Exception:
        pass
    try:
        return subprocess.run(['pgrep', '-x', 'dhcpd'], capture_output=True,
                              timeout=5).returncode == 0
    except Exception:
        return False


def stop_dhcp_best_effort():
    docker_dhcp_mode = os.environ.get('NFA_DHCP_MODE', '').strip().lower()
    if docker_dhcp_mode not in ('disabled', 'host'):
        for svc in ('isc-dhcp-server', 'dhcpd'):
            try:
                subprocess.run(['sudo', 'systemctl', 'stop', svc], capture_output=True,
                               text=True, timeout=10)
            except Exception:
                pass
    try:
        kill_command = ['pkill', '-x', 'dhcpd']
        if docker_dhcp_mode not in ('disabled', 'host') or os.geteuid() != 0:
            kill_command.insert(0, 'sudo')
        subprocess.run(kill_command, capture_output=True, timeout=5)
    except Exception:
        pass


def persist_docker_dhcp_desired_state(running):
    """Persist the Docker DHCP lifecycle choice across container recreation."""
    mode = os.environ.get('NFA_DHCP_MODE', '').strip().lower()
    if mode not in ('disabled', 'host'):
        return
    atomic_write_text(
        DHCP_DESIRED_STATE_FILE,
        'running\n' if running else 'stopped\n',
        0o664,
    )


def systemd_has_unit(service):
    """False without systemd too. Then NFA starts and stops dhcpd itself."""
    try:
        result = subprocess.run(['systemctl', 'show', '-p', 'LoadState', '--value', service],
                                capture_output=True, text=True, timeout=5)
        return result.returncode == 0 and result.stdout.strip() in ('loaded', 'masked')
    except Exception:
        return False


def control_dhcp_unit(service, action):
    """start, stop or restart a unit of systemd. Returns (success, message)."""
    try:
        result = subprocess.run(['sudo', 'systemctl', action, service],
                                capture_output=True, text=True, timeout=15)
    except Exception as exc:
        return False, f'{service}: {exc}'
    if result.returncode:
        detail = (result.stderr or result.stdout).strip().split('\n')[0]
        return False, f'{service}: {detail[:200] or action + " failed"} (see DHCP log)'
    if action == 'stop':
        # One that an older NFA started beside the unit does not end with it.
        conf = os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf').replace('.', '[.]')
        if subprocess.run(['pgrep', '-f', f'dhcpd -d -cf {conf} '], capture_output=True, timeout=5).returncode == 0:
            subprocess.run(['sudo', 'pkill', '-x', 'dhcpd'], capture_output=True, timeout=5)
        return True, f'{service} stopped'
    # systemd answers before dhcpd finds port 67 taken and ends.
    time.sleep(1)
    verify = subprocess.run(['systemctl', 'is-active', service],
                            capture_output=True, text=True, timeout=5)
    if verify.stdout.strip() != 'active':
        return False, f'{service} ended right after its start (see DHCP log)'
    return True, f'{service} {action}ed'


def restart_dhcp():
    """Restart ISC DHCP server. Returns (success, message)."""
    docker_dhcp_mode = os.environ.get('NFA_DHCP_MODE', '').strip().lower()
    if docker_dhcp_mode == 'disabled':
        return False, ('DHCP is disabled in Docker bridge/monitoring mode; '
                       'use docker-compose.provisioning.yml on a Linux host')
    if docker_dhcp_mode not in ('disabled', 'host'):
        for svc in ['isc-dhcp-server', 'dhcpd']:
            if systemd_has_unit(svc):
                # Never start one beside a unit: Stop would not reach it.
                return control_dhcp_unit(svc, 'restart')
    
    # Try direct dhcpd restart (Docker). Use -d so dhcpd logs to stderr, redirected to
    # DHCP_LOG_FILE (no syslog/journald in the container); detach so it survives the CGI.
    try:
        # Kill existing
        kill_command = ['pkill', '-x', 'dhcpd']
        if docker_dhcp_mode not in ('disabled', 'host') or os.geteuid() != 0:
            kill_command.insert(0, 'sudo')
        subprocess.run(kill_command, capture_output=True, timeout=5)
        # Find interface
        iface = read_isc_dhcp_interface() or 'eth0'
        logpath = os.environ.get('DHCP_LOG_FILE', '/var/log/nfa/dhcpd.log')
        try:
            os.makedirs(os.path.dirname(logpath), exist_ok=True)
        except Exception:
            pass
        try:
            logf = open(logpath, 'a')
        except Exception:
            logf = subprocess.DEVNULL
        conf = os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf')
        # Start detached, foreground (-d) so its packet log goes to the file.
        if docker_dhcp_mode in ('disabled', 'host'):
            start_command = [DOCKER_DHCP_GUARD, '-d', '-cf', conf, iface]
            if os.geteuid() != 0:
                start_command.insert(0, 'sudo')
        else:
            start_command = ['sudo', 'dhcpd', '-d', '-cf', conf, iface]
        try:
            proc = subprocess.Popen(
                start_command,
                stdout=logf, stderr=logf, start_new_session=True
            )
        finally:
            if logf is not subprocess.DEVNULL:
                logf.close()
        time.sleep(0.8)
        if proc.poll() is not None and proc.returncode not in (0, None):
            return False, "dhcpd failed to start (see DHCP log)"
        return True, "dhcpd restarted (logging to %s)" % logpath
    except Exception as e:
        return False, str(e)

def action_ping_scan():
    """Parallel ping all binding IPs, then read local ARP for MAC cross-reference.
    Much more accurate than fabric-tables — gives real-time reachability + MAC match.
    """
    bindings = parse_dhcp_hosts(get_dhcp_hosts_path(), strict=False)
    if not bindings:
        error_json("No bindings to scan")
    
    # Step 1: use two ICMP samples and an independent TCP/22 probe.  ICMP is a
    # signal, not the sole reachability decision (many management networks
    # intentionally filter it).
    def ping_one(ip):
        try:
            r = subprocess.run(
                ['ping', '-c', '2', '-W', '1', '-i', '0.2', ip],
                capture_output=True, text=True, timeout=4
            )
            return ip, r.returncode == 0
        except Exception:
            return ip, False

    def tcp_one(ip):
        # Closing right after the connect makes sshd log
        # "kex_exchange_identification: Connection closed by remote host" at
        # error priority on every probed switch, every discovery cycle.
        # Finishing the identification exchange leaves an info line only. A
        # busy switch opens the port at once and takes seconds for its banner:
        # said first, our name is there whenever sshd comes to read it.
        try:
            with socket.create_connection((ip, 22), timeout=0.75) as conn:
                try:
                    conn.sendall(b'SSH-2.0-NFA_probe\r\n')
                    conn.settimeout(0.75)
                    conn.recv(256)
                except Exception:
                    # The courtesy never changes the answer: the port is open.
                    pass
                return ip, True
        except OSError:
            return ip, False
    
    ping_results = {}  # ip -> True/False
    with ThreadPoolExecutor(max_workers=250) as executor:
        futures = {executor.submit(ping_one, b['ip']): b['ip'] for b in bindings}
        for future in as_completed(futures):
            ip, alive = future.result()
            ping_results[ip] = alive
    tcp_results = {}
    with ThreadPoolExecutor(max_workers=200) as executor:
        futures = {executor.submit(tcp_one, b['ip']): b['ip'] for b in bindings}
        for future in as_completed(futures):
            ip, reachable = future.result()
            tcp_results[ip] = reachable
    
    # Step 2: Read local ARP table (populated by the pings we just did)
    local_arp = {}  # ip -> mac
    try:
        r = subprocess.run(['ip', 'neigh', 'show'], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            for line in r.stdout.strip().split('\n'):
                parts = line.split()
                # Format: IP dev IFACE lladdr MAC state
                if 'lladdr' in parts:
                    ip = parts[0]
                    mac_idx = parts.index('lladdr') + 1
                    if mac_idx < len(parts):
                        local_arp[ip] = parts[mac_idx].lower()
    except Exception:
        pass
    
    # Step 3: Cross-reference
    entries = []
    for b in bindings:
        hostname = b['hostname']
        binding_mac = b['mac'].lower()
        binding_ip = b['ip']
        icmp_alive = ping_results.get(binding_ip, False)
        tcp_alive = tcp_results.get(binding_ip, False)
        disc_mac = local_arp.get(binding_ip, '')
        alive = bool(icmp_alive or tcp_alive or disc_mac)
        
        entry = {
            'hostname': hostname,
            'binding_mac': b['mac'],
            'binding_ip': binding_ip,
            'discovered_mac': disc_mac,
            'source': '+'.join(name for name, present in (
                ('ICMP', icmp_alive), ('ARP', bool(disc_mac)),
                ('TCP22', tcp_alive)
            ) if present),
            'status': 'unreachable'
        }
        
        if alive and disc_mac:
            if disc_mac == binding_mac:
                entry['status'] = 'match'
            else:
                entry['status'] = 'mismatch'
        elif alive and not disc_mac:
            # Reachable does not prove the expected L2 identity.  Do not turn
            # missing ARP evidence into a false MAC match.
            entry['status'] = 'unknown'
        # else: unreachable
        
        entries.append(entry)
    
    result_json({"success": True, "entries": entries, "scan_type": "ping"})

# Runs as NFA_USER: one command on many switches, twenty at a time.
SSH_SWEEP = """
import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor, as_completed
targets, command, timeout = json.load(sys.stdin)
def ask(key):
    try:
        r = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=3',
                            '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
                            '-o', 'LogLevel=ERROR', targets[key], command],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
        return key, r.returncode, r.stdout, r.stderr
    except Exception:
        return key, None, '', ''
with ThreadPoolExecutor(max_workers=20) as executor:
    try:
        for answer in as_completed([executor.submit(ask, key) for key in targets]):
            print(json.dumps(answer.result()), flush=True)
    except BrokenPipeError:     # nobody waits for the answers any more
        executor.shutdown(cancel_futures=True)
"""


def ssh_sweep(targets, command, timeout=10):
    """Run one command on many switches: yields (key, returncode, stdout, stderr) as they answer.

    One sudo session for all of them. sudo writes every call with its whole
    command into the login log of the server: with a call per switch, a fabric
    of 570 switches filled it with 200 MB a day.
    """
    with subprocess.Popen(['sudo', '-u', NFA_USER, 'bash', '-c', 'exec python3 -I -c "$0"', SSH_SWEEP],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as child:
        try:
            with child.stdin:
                json.dump([targets, command, timeout], child.stdin)
        except BrokenPipeError:
            pass
        for line in child.stdout:
            yield json.loads(line)


def run_subnet_scan(apply_post_provision=True, heartbeat=None, *, approval=None, approved=None):
    """Full subnet discovery: ping all IPs in range, ARP for MACs, SSH probe for classification,
    post-provision actions (sw-base, ztp disable, hostname set) for newly provisioned devices.
    heartbeat, when given, is called between scan phases so the discovery
    worker's liveness record stays fresh during long scans. approved: the hostnames that somebody
    was shown and agreed to; any other switch with an action to do is left alone and is named in
    the result as would_change. None: all of them."""
    
    from addressing import normalize_address, address_family

    # Read the range and mutation policy together. A missing key has a
    # documented default, but an unreadable file grants no authority.
    revision = None
    try:
        if approval is not None:
            settings, revision = read_nfa_conf_values(with_revision=True)
        else:
            settings = read_nfa_conf_values()
    except (OSError, UnicodeError):
        settings = None
    disc_range = (settings or {}).get('DISCOVERY_RANGE', DISCOVERY_RANGE)
    if not disc_range:
        disc_range = default_discovery_range()
    if approval is not None and (
        approval.get('trigger') != 'manual' or not revision or
        approval.get('settings_revision') != revision or
        approval.get('discovery_range') != disc_range or
        not 0 <= time.time() - approval.get('created_at', 0) < 300
    ):
        raise ValueError('Scan approval expired or settings changed. Review Discover settings and start a new scan.')
    
    if not disc_range:
        raise ValueError("No discovery range configured. Enter a range of up to 1500 targets in Discover.")
    
    all_ips = ip_range_to_list(disc_range)
    if not all_ips:
        raise ValueError('Invalid discovery range. Use IPv4/IPv6 addresses, bounded ranges or small CIDRs (max 1500 targets); link-local IPv6 requires %interface.')
    # Safety limit: prevent memory/timeout bombs from huge ranges
    if len(all_ips) > 1500:
        raise ValueError(f"Discovery range too large: {len(all_ips)} IPs (max 1500). Narrow the range.")
    
    # Use one normalized inventory snapshot for discovery. Every mutation is
    # re-authorized against the current snapshot again immediately beforehand.
    inv_bindings = load_canonical_inventory_bindings()
    binding_by_ip = {b['ip']: b for b in inv_bindings}
    binding_by_hostname = {b.get('hostname',''): b for b in inv_bindings if b.get('hostname')}
    
    # Load devices.yaml for hostname resolution + roles + SSH usernames
    devices_yaml = {}    # ip -> hostname
    devices_roles = {}   # hostname -> role
    devices_ssh_by_ip = {}
    devices_ssh_by_host = {}
    default_ssh_user = 'cumulus'
    devices_path = os.path.join(NFA_DIR, 'devices.yaml')
    if os.path.exists(devices_path):
        from parse_devices import load_provision_devices
        default_ssh_user, rows = load_provision_devices(devices_path)
        for ip, user, hostname, role in rows:
            devices_yaml[ip] = hostname
            devices_ssh_by_ip[ip] = user
            devices_ssh_by_host[hostname.rstrip('.').lower()] = user
            if role:
                devices_roles[hostname] = role

    def resolve_scan_ssh_user(ip='', hostname='', explicit=''):
        exp = str(explicit or '').strip()
        if exp:
            from parse_devices import SSH_USERNAME_RE
            if not SSH_USERNAME_RE.fullmatch(exp):
                raise ValueError('Invalid SSH username')
            return exp
        if ip and ip in devices_ssh_by_ip:
            return devices_ssh_by_ip[ip]
        hkey = str(hostname or '').strip().rstrip('.').lower()
        if hkey and hkey in devices_ssh_by_host:
            return devices_ssh_by_host[hkey]
        return default_ssh_user
    
    # Check if range contains non-private IPs (possible typo like 92.x instead of 192.x)
    non_private = []
    for ip in all_ips[:5]:  # sample first 5
        if address_family(ip) != 4:
            continue
        parts = ip.split('.')
        first = int(parts[0]) if parts else 0
        if not (first == 10 or (first == 172 and 16 <= int(parts[1]) <= 31) or (first == 192 and int(parts[1]) == 168)
                or (first == 100 and 64 <= int(parts[1]) <= 127)):
            non_private.append(ip)
    
    warning = ''
    if non_private:
        warning = f"Warning: range contains non-private IPs ({non_private[0]}...). Typo? Scan continues with short timeout."
    
    # Step 1: ICMP is a useful signal, but never the sole reachability gate.
    # Two samples reduce one-packet false negatives; TCP/ARP/SSH below remain
    # authoritative when ICMP is filtered.
    ping_wait = '0.5' if non_private else '1'
    
    def ping_one(ip):
        try:
            family_flag = ['-6'] if address_family(ip) == 6 else []
            r = subprocess.run(['ping'] + family_flag + ['-c', '2', '-W', ping_wait, '-i', '0.2', ip],
                             capture_output=True, text=True, timeout=4)
            return ip, r.returncode == 0
        except Exception:
            return ip, False
    
    ping_results = {}
    with ThreadPoolExecutor(max_workers=250) as executor:
        futures = {executor.submit(ping_one, ip): ip for ip in all_ips}
        for future in as_completed(futures):
            ip, alive = future.result()
            ping_results[ip] = alive
    if heartbeat:
        heartbeat()

    # Step 2: Read family-specific neighbours. A link-local NDP address is
    # meaningful only on the interface reported by the kernel. Stale NDP can
    # supply a MAC/candidate, but cannot by itself prove the device is online.
    local_arp = {}
    neighbor_alive = set()
    neighbor_states = {}
    families = {address_family(ip) for ip in all_ips}
    for family in sorted(families):
        command = ['ip', 'neigh', 'show'] if family == 4 else ['ip', '-6', 'neigh', 'show']
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=5)
            if result.returncode != 0:
                continue
            for line in result.stdout.splitlines():
                parts = line.split()
                if not parts or 'lladdr' not in parts or {'FAILED', 'INCOMPLETE'} & set(parts):
                    continue
                mac_idx = parts.index('lladdr') + 1
                if mac_idx >= len(parts):
                    continue
                raw_ip = parts[0]
                scopes = ['']
                if family == 6 and ipaddress.ip_address(raw_ip).is_link_local:
                    if 'dev' not in parts or parts.index('dev') + 1 >= len(parts):
                        continue
                    iface = parts[parts.index('dev') + 1]
                    scopes = [iface]
                    try:
                        scopes.append(str(socket.if_nametoindex(iface)))
                    except OSError:
                        pass
                state = next((item for item in reversed(parts) if item in {
                    'REACHABLE', 'STALE', 'DELAY', 'PROBE', 'PERMANENT', 'NOARP'
                }), '')
                for scope in scopes:
                    try:
                        ip = normalize_address(raw_ip + (f'%{scope}' if scope else ''))
                    except ValueError:
                        continue
                    if address_family(ip) != family:
                        continue
                    # Preserve a positive observation if the same address
                    # also appears on another interface in a cached state.
                    if ip in neighbor_alive and state != 'REACHABLE':
                        continue
                    local_arp[ip] = parts[mac_idx].lower()
                    neighbor_states[ip] = state
                    if state == 'REACHABLE':
                        neighbor_alive.add(ip)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            continue

    # TCP/22 is probed independently so ICMP-filtered devices are still
    # classified. Keep the timeout short and concurrency bounded.
    def tcp22_one(ip):
        # Finish the SSH identification exchange before closing: a bare
        # connect/close is logged by sshd as an error on the device. Ours goes
        # first: a busy one takes seconds for its banner.
        try:
            with socket.create_connection((ip, 22), timeout=0.75) as conn:
                try:
                    conn.sendall(b'SSH-2.0-NFA_probe\r\n')
                    conn.settimeout(0.75)
                    conn.recv(256)
                except Exception:
                    # The courtesy never changes the answer: the port is open.
                    pass
                return ip, True
        except OSError:
            return ip, False

    tcp_results = {}
    with ThreadPoolExecutor(max_workers=200) as executor:
        futures = {executor.submit(tcp22_one, ip): ip for ip in all_ips}
        for future in as_completed(futures):
            ip, is_open = future.result()
            tcp_results[ip] = is_open
    if heartbeat:
        heartbeat()

    # Inventory addresses always receive an SSH attempt even when neither ICMP
    # nor the short TCP probe answered. Unknown addresses need at least one
    # positive network signal to avoid a full-range slow SSH sweep.
    probe_ips = [
        ip for ip in all_ips
        if ping_results.get(ip) or tcp_results.get(ip) or ip in local_arp
        or ip in binding_by_ip or ip in devices_yaml
    ]

    # Step 3: SSH probe candidates for classification + per-action state.
    def probe_target(ip):
        """SSH with key auth, as the device's configured SSH user."""
        binding = binding_by_ip.get(ip)
        probe_host = (binding.get('hostname', '') if binding else '') or devices_yaml.get(ip, '')
        return f'{resolve_scan_ssh_user(ip=ip, hostname=probe_host)}@{ip}'

    # ztp notes its process there and looks for it in the same way.
    ztp_at_work = "ztp=; test \"$(cat /proc/$(cat /var/run/ztp.run 2>/dev/null)/comm 2>/dev/null)\" != ztp || ztp=runs; "
    probe_command = (
        "echo NFA_OK; "
        "printf 'NFA_SERIAL=%s\\n' \"$(sudo -n dmidecode -s system-serial-number 2>/dev/null | head -1)\"; "
        "printf 'NFA_MGMT_MAC=%s\\n' \"$(cat /sys/class/net/eth0/address 2>/dev/null | head -1)\"; "
        f"printf 'NFA_BASE_HASH=%s\\n' \"$(sudo -n head -n 1 {shlex.quote(BASE_STATE_FILE)} 2>/dev/null || true)\"; "
        # A switch provisioned by LLDPq carries /etc/lldpq-* markers
        # instead. They count as completed, so the first Scan after
        # moving to NFA is not a rollout across the whole fabric.
        f"{{ test -f {LEGACY_BASE_MARKER} || test -f /etc/lldpq-base-config.sha256 "
        f"|| test -f /etc/lldpq-base-deployed; }} "
        "&& echo NFA_LEGACY_BASE=1 || echo NFA_LEGACY_BASE=0; "
        f"test ! -f {BASE_STATE_FILE} || echo NFA_BASE_FILE=1; "
        # Our script has its folder while it works.
        + ztp_at_work +
        "test -z \"$ztp\" || ! ls -d /tmp/nfa-ztp.* >/dev/null 2>&1 || echo NFA_ZTP_SCRIPT=1; "
        # Between two tries: ztp notes how the script has ended, and starts a failed one again.
        "test -z \"$ztp\" || ! awk '/^\\[/ { on = /Most Recent/ } on && tolower($0) ~ /^result.*script failure/ { bad = 1 } END { exit !bad }' "
        "/var/lib/cumulus/ztp/ztp_state.log 2>/dev/null || echo NFA_ZTP_FAILED=1; "
        # Not "ztp -s": it prints this word too, and leaves an empty
        # folder in the /tmp of the switch each time it is asked.
        f"if test -f {ZTP_STATE_FILE}; then "
        f"if test \"$(cat {ZTP_STATE_FILE} 2>/dev/null)\" = disabled; then "
        "case $(systemctl is-enabled ztp.service 2>/dev/null) in "
        "disabled) echo NFA_ZTP_DISABLED=1;; "
        # Switched on again and at work: "ztp -d" would stop it.
        "enabled) if test -n \"$ztp\"; then echo NFA_ZTP_DISABLED=unknown; else echo NFA_ZTP_DISABLED=0; fi;; "
        "*) echo NFA_ZTP_DISABLED=unknown;; esac; "
        "else echo NFA_ZTP_DISABLED=unknown; fi; "
        "elif test -f /etc/lldpq-ztp-disabled; then echo NFA_ZTP_DISABLED=1; "
        "else echo NFA_ZTP_DISABLED=0; fi; "
        "printf 'NFA_HOSTNAME=%s\\n' \"$(hostname)\""
    )

    def read_probe(ip, returncode, stdout, stderr):
        """Returns: probe dict with device_type, serial, and post-provision state."""
        if returncode == 0 and 'NFA_OK' in stdout:
            values = {}
            for line in stdout.splitlines():
                if '=' in line:
                    key, value = line.split('=', 1)
                    values[key.strip()] = value.strip()
            serial = values.get('NFA_SERIAL', '')
            if not serial or serial.lower() in ('', 'na', 'n/a', 'not specified', 'none'):
                serial = ''
            base_hash = values.get('NFA_BASE_HASH', '')
            bad_hash = bool((base_hash or values.get('NFA_BASE_FILE') == '1')
                            and not re.fullmatch(r'[0-9a-fA-F]{64}', base_hash))
            return {
                'ip': ip, 'device_type': 'provisioned', 'serial': serial,
                'ssh_seen': True,
                'management_mac': normalize_identity_mac(
                    values.get('NFA_MGMT_MAC', '')
                ),
                'base_hash': '' if bad_hash else base_hash,
                'base_marker_invalid': bad_hash,
                'ztp_unverified': values.get('NFA_ZTP_DISABLED') == 'unknown',
                'ztp_script_runs': '1' in (values.get('NFA_ZTP_SCRIPT'), values.get('NFA_ZTP_FAILED')),
                'ztp_failed': values.get('NFA_ZTP_FAILED') == '1',
                # Modern installs also touch the aggregate marker. Never
                # let that compatibility file hide a damaged manifest.
                'legacy_base': not bad_hash and values.get('NFA_LEGACY_BASE') == '1',
                'ztp_disabled': values.get('NFA_ZTP_DISABLED') == '1',
                'actual_hostname': values.get('NFA_HOSTNAME', ''),
            }
        stderr = stderr.lower()
        if 'permission denied' in stderr:
            return {'ip': ip, 'device_type': 'not_provisioned', 'serial': '', 'ssh_seen': True}
        if 'connection refused' in stderr:
            return {'ip': ip, 'device_type': 'other', 'serial': '', 'ssh_seen': True}
        return {'ip': ip, 'device_type': 'other', 'serial': '', 'ssh_seen': False}

    ssh_results = {ip: read_probe(ip, None, '', '') for ip in probe_ips}
    for ip, *answer in ssh_sweep({ip: probe_target(ip) for ip in probe_ips}, probe_command):
        ssh_results[ip] = read_probe(ip, *answer)
        # Per-completion: this sweep alone can exceed the stall window
        if heartbeat:
            heartbeat()

    # From 0.1.66 to 0.1.82 each look at ZTP left an empty folder on the
    # switch. Every switch is cleaned once.
    try:
        with open(DISCOVERY_CACHE_FILE) as handle:
            swept = {entry['ip']: entry['ztp_folders_swept'] for entry in json.load(handle)['entries']
                     if entry.get('ztp_folders_swept')}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        swept = {}
    due = {ip: probe['serial'] or probe['management_mac'] or 'unnamed' for ip, probe in ssh_results.items()
           if probe.get('ztp_disabled')}
    due = {ip: switch for ip, switch in due.items() if swept.get(ip) != switch}
    if due:
        sweep_command = ztp_at_work + (
            "test -n \"$ztp\" || { sudo -n find /tmp -mindepth 1 -maxdepth 1 -type d -name 'ztp-home-*' "
            "-mmin +60 -empty -delete && echo NFA_SWEPT; }")
        for ip, _code, stdout, _stderr in ssh_sweep({ip: probe_target(ip) for ip in due}, sweep_command, 60):
            if 'NFA_SWEPT' in stdout:
                swept[ip] = due[ip]
            if heartbeat:
                heartbeat()

    reachable_ips = [
        ip for ip in all_ips
        if ping_results.get(ip) or tcp_results.get(ip) or ip in neighbor_alive
        or ssh_results.get(ip, {}).get('ssh_seen')
    ]

    # Step 4: Build entries with cross-reference
    entries = []
    for ip in all_ips:
        icmp_alive = ping_results.get(ip, False)
        tcp_open = tcp_results.get(ip, False)
        probe = ssh_results.get(ip, {})
        neighbor_seen = ip in neighbor_alive
        ipv6 = address_family(ip) == 6
        # A routed target can have no local neighbour, or a stale one.
        # Use the same MAC for the identity decision, display and export.
        neighbor_mac = local_arp.get(ip, '')
        disc_mac = probe.get('management_mac') or (neighbor_mac if neighbor_seen else '')
        alive = bool(icmp_alive or tcp_open or neighbor_seen or probe.get('ssh_seen'))
        binding = binding_by_ip.get(ip)
        
        hostname = ''
        binding_mac = ''
        binding_serial = ''
        binding_ip = ip
        mac_status = ''
        identity_verified = False
        identity_error = ''
        
        if binding:
            hostname = binding['hostname']
            binding_mac = binding['mac']
            binding_serial = binding.get('serial', '')
            # A binding without a MAC ('-') has nothing to compare: it is
            # unknown, not a mismatch that inflates the card and blocks
            # Re-deploy.
            known_mac = str(binding_mac or '').strip().lower()
            if known_mac in ('', '-'):
                known_mac = ''
            if alive and disc_mac and known_mac:
                mac_status = 'match' if disc_mac == known_mac else 'mismatch'
            elif alive:
                mac_status = 'unknown'
            else:
                mac_status = 'unreachable'
            if alive:
                identity_verified, identity_error = evaluate_device_identity(
                    binding, disc_mac, probe.get('serial', '')
                )
        else:
            hostname = devices_yaml.get(ip, '')
            if ipv6 and not hostname and is_valid_provision_hostname(probe.get('actual_hostname', '')):
                # IPv6 has no DHCP reservation from which to obtain a name.
                # Use the authenticated SSH observation for explicit import.
                hostname = probe['actual_hostname']
            mac_status = 'no_binding'
        
        if not alive:
            device_type = 'unreachable'
        else:
            device_type = probe.get('device_type', 'other')
        
        # Resolve role from devices.yaml
        entry_role = devices_roles.get(hostname, '')
        
        entry = {
            'ip': ip,
            'ip_version': 6 if ipv6 else 4,
            'monitor_only': ipv6,
            'hostname': hostname,
            'binding_mac': binding_mac,
            'binding_serial': binding_serial,
            'discovered_mac': disc_mac,
            'neighbor_mac': neighbor_mac,
            'device_type': device_type,
            'mac_status': mac_status,
            'serial': probe.get('serial', ''),
            'role': entry_role,
            'source': '+'.join(name for name, present in (
                ('ICMPv6' if ipv6 else 'ICMP', icmp_alive),
                ('NDP' if ipv6 else 'ARP', neighbor_seen),
                ('TCP22', tcp_open), ('SSH', bool(probe.get('ssh_seen')))
            ) if present),
            'has_binding': binding is not None,
            'automation_disabled': bool(binding and binding.get('commented')),
            'identity_verified': identity_verified,
            'identity_error': identity_error,
            'post_provision': 'already' if (probe.get('base_hash') or probe.get('legacy_base')) else None,
            'base_manifest': probe.get('base_hash', ''),
            'base_marker_invalid': bool(probe.get('base_marker_invalid')),
            'ztp_unverified': bool(probe.get('ztp_unverified')),
            'ztp_script_runs': bool(probe.get('ztp_script_runs')),
            'ztp_failed': bool(probe.get('ztp_failed')),
            'legacy_base': bool(probe.get('legacy_base')),
            'ztp_disabled': bool(probe.get('ztp_disabled')),
            'ztp_folders_swept': swept.get(ip, ''),
            'actual_hostname': probe.get('actual_hostname', ''),
            'reachability': 'ssh' if probe.get('ssh_seen') else (
                'tcp22' if tcp_open else (('ndp' if ipv6 else 'arp') if neighbor_seen else ('icmp' if icmp_alive else 'none'))
            ),
            'neighbor_state': neighbor_states.get(ip, ''),
            'signals': {'icmp': icmp_alive, 'arp': neighbor_seen and not ipv6,
                        'ndp': neighbor_seen and ipv6,
                        'tcp22': tcp_open, 'ssh': bool(probe.get('ssh_seen'))},
        }
        entries.append(entry)
    
    # Step 5: Apply each requested post-provision action independently. Legacy
    # aggregate markers are treated as already complete to avoid surprising
    # mass redeployment during migration.
    def settings_current():
        try:
            if settings is None:
                return False
            if approval is not None:
                current, token = read_nfa_conf_values(with_revision=True)
                if token != revision:
                    return False
            else:
                current = read_nfa_conf_values()
            return current == settings and disc_range == (
                current.get('DISCOVERY_RANGE', DISCOVERY_RANGE) or default_discovery_range()
            )
        except (OSError, UnicodeError):
            return False

    settings_warning = ('Discovery settings unavailable or changed. '
                        'Automatic actions skipped. Review settings and scan again.')
    if apply_post_provision and not settings_current():
        apply_post_provision = False
        warning = (warning + ' ' + settings_warning).strip()
    auto_base = (settings or {}).get('AUTO_BASE_CONFIG', 'true') == 'true'
    auto_ztp = (settings or {}).get('AUTO_ZTP_DISABLE', 'true') == 'true'
    auto_host = (settings or {}).get('AUTO_SET_HOSTNAME', 'true') == 'true'
    try:
        available_base_files, current_base_manifest = base_config_manifest(
            list(FILE_DEPLOY_MAP.keys())
        )
    except Exception:
        available_base_files, current_base_manifest = [], ''

    would_change = []
    if apply_post_provision and (auto_base or auto_ztp or auto_host):
        def pending_post_provision_actions(entry):
            # Discovery is allowed to finish a genuinely new/incomplete
            # provisioning run.  A changed local sw-base manifest is an
            # upgrade concern and must not turn a routine Scan into a rollout
            # across every existing device.
            # Legacy NFA_LEGACY_BASE markers are trusted as-is; deployed
            # files are never re-verified or migrated to the manifest marker.
            base_complete = bool(
                entry.get('base_manifest') or entry.get('legacy_base')
            )
            return {
                'base_config': bool(
                    auto_base and not base_complete
                ),
                'ztp_disable': bool(
                    auto_ztp and not entry.get('ztp_disabled')
                ),
                'hostname': bool(
                    auto_host and entry.get('hostname') and
                    not same_switch_name(entry.get('actual_hostname'), entry['hostname'])
                ),
            }

        def has_pending_post_provision_action(entry):
            return any(pending_post_provision_actions(entry).values())

        def initial_post_provision_actions(entry, block_pending=False):
            pending = pending_post_provision_actions(entry)
            actions = {
                'base_config': (
                    'skipped' if not auto_base
                    else 'already'
                ),
                'ztp_disable': 'skipped' if not auto_ztp else 'already',
                'hostname': 'skipped' if not auto_host else 'already',
            }
            if block_pending:
                for action_name, is_pending in pending.items():
                    if is_pending:
                        actions[action_name] = 'blocked'
            return actions, pending

        provisioned_entries = [
            e for e in entries
            if not e['monitor_only'] and not e['automation_disabled']
            and e['device_type'] == 'provisioned' and e['has_binding']
            and e.get('identity_verified') and not e['ztp_script_runs']
            and has_pending_post_provision_action(e)
        ]
        if approved is not None:
            # A name with an underscore cannot be set: nothing to ask, the row of the switch says it
            possible = {e['ip']: [name for name, is_pending in pending_post_provision_actions(e).items()
                                  if is_pending and not (name == 'hostname' and '_' in e['hostname'].partition('.')[0])] for e in provisioned_entries}
            would_change = [
                {'hostname': e['hostname'], 'ip': e['ip'], 'calls_itself': e['actual_hostname'], 'actions': possible[e['ip']]}
                for e in provisioned_entries if possible[e['ip']] and e['hostname'] not in approved]
            provisioned_entries = [e for e in provisioned_entries if not possible[e['ip']] or e['hostname'] in approved]
        # The ZTP script lets us in before it applies the configuration. To
        # disable ZTP, or to set the hostname, would stop it half way.
        blocked_entries = [
            e for e in entries
            if not e['monitor_only'] and not e['automation_disabled']
            and e['device_type'] == 'provisioned' and e['has_binding']
            and (not e.get('identity_verified') or e['ztp_script_runs'])
            and has_pending_post_provision_action(e)
        ]

        def post_provision_one_locked(entry, canonical):
            ip = canonical['ip']
            hostname = canonical['hostname']
            identity_guard = remote_identity_guard_shell(
                canonical.get('expected_mac', ''),
                canonical.get('expected_serial', ''),
            )
            actions, pending = initial_post_provision_actions(entry)
            changed = False

            def approved(action):
                # Device queues and earlier actions can take minutes. Recheck
                # the captured policy under the device lock before each write.
                if not pending[action]:
                    return False
                if not entry.get('settings_changed') and settings_current():
                    return True
                entry['settings_changed'] = True
                entry['post_provision_error'] = settings_warning
                actions[action] = 'blocked'
                return False

            # Presence of either generation's marker means automatic
            # post-provisioning has already completed.  Manifest drift is
            # handled by the explicit Base Config deployment workflow, not by
            # a discovery scan.
            needs_base = approved('base_config')
            # The old aggregate marker only proves that the legacy base copy
            # ran.  It says nothing about ZTP or hostname, so those two steps
            # must use their own observed state.

            ssh_user = resolve_scan_ssh_user(
                ip=ip,
                hostname=hostname,
                explicit=canonical.get('username', ''),
            )

            if needs_base and (entry['base_marker_invalid'] or not current_base_manifest or
                               set(available_base_files) != set(FILE_DEPLOY_MAP)):
                # A damaged completion marker is not a request to roll out
                # new files. A partial rollout must not disable ZTP either.
                actions['base_config'] = 'blocked'
                entry['post_provision_error'] = (
                    'Invalid Base Config marker. Verify the device and deploy explicitly.'
                    if entry['base_marker_invalid'] else 'Missing or unreadable Base Config files.'
                )
            elif needs_base:
                result = _deploy_to_device(
                    dict(canonical, username=ssh_user, base_manifest=current_base_manifest),
                    available_base_files, False
                )
                actions['base_config'] = 'success' if result.get('success') else 'failed'
                changed = changed or result.get('success', False)
                if result.get('success'):
                    # Without the marker of an earlier one: a new system.
                    forget_host_key(ip)

            ssh_base = [
                'sudo', '-u', NFA_USER, 'ssh', '-o', 'BatchMode=yes',
                '-o', 'ConnectTimeout=5', '-o', 'StrictHostKeyChecking=no',
                '-o', 'UserKnownHostsFile=/dev/null', '-o', 'LogLevel=ERROR',
                f'{ssh_user}@{ip}'
            ]
            needs_ztp = approved('ztp_disable')
            if needs_ztp and (entry['ztp_unverified'] or entry['base_marker_invalid']
                              or actions['base_config'] in ('blocked', 'failed')):
                actions['ztp_disable'] = 'blocked'
                if entry['ztp_unverified']:
                    entry.setdefault('post_provision_error', 'Could not verify ZTP state. Check the switch.')
            elif needs_ztp:
                command = "set -e; " + identity_guard + "; " + disable_ztp_shell()
                try:
                    result = subprocess.run(ssh_base + [command], capture_output=True,
                                            text=True, timeout=30)
                    actions['ztp_disable'] = 'success' if result.returncode == 0 else 'failed'
                    changed = changed or result.returncode == 0
                except Exception:
                    actions['ztp_disable'] = 'failed'

            # NVUE takes no domain in a hostname
            switch_name = hostname.partition('.')[0]
            if pending['hostname'] and '_' in switch_name:
                actions['hostname'] = 'blocked'
                entry.setdefault('post_provision_error', f'Hostname: NVUE takes no underscore, {switch_name} cannot be set.')
            elif approved('hostname'):
                try:
                    result = subprocess.run(
                        ssh_base + ["set -e; " + identity_guard + "; " + set_hostname_shell(switch_name)],
                        capture_output=True, text=True, timeout=45)
                    actions['hostname'] = 'success' if result.returncode == 0 else 'failed'
                    changed = changed or result.returncode == 0
                    reason = (result.stderr or '').strip().splitlines()[-1:]
                    if result.returncode != 0 and reason:
                        entry.setdefault('post_provision_error', f'Hostname: {reason[0][:200]}')
                except Exception:
                    actions['hostname'] = 'failed'

            failed = any(value in ('failed', 'blocked') for value in actions.values())
            status = 'failed' if failed else ('deployed' if changed else 'already')
            return ip, status, actions

        def post_provision_one(entry):
            requested = {
                'ip': entry['ip'], 'hostname': entry['hostname'],
                'automatic_provision': True,
                'expected_mac': entry.get('binding_mac', ''),
                'expected_serial': entry.get('binding_serial', ''),
            }
            try:
                # One lock covers legacy adoption, base copy, ZTP and hostname
                # so NVUE mutations cannot interleave for the same switch.
                with canonical_device_mutation(requested) as canonical:
                    return post_provision_one_locked(entry, canonical)
            except Exception as exc:
                entry['identity_error'] = f'Target authorization failed: {exc}'
                actions, _pending = initial_post_provision_actions(
                    entry, block_pending=True
                )
                return entry['ip'], 'failed', actions

        # Run post-provision in parallel (limited workers since these are heavier)
        post_results = {}
        post_action_results = {}
        for entry in blocked_entries:
            actions, _pending = initial_post_provision_actions(
                entry, block_pending=True
            )
            if entry['ztp_script_runs']:
                entry['post_provision_error'] = (
                    'The ZTP script has failed on this switch, and ZTP tries it again. On the switch: sudo journalctl -u ztp'
                    if entry['ztp_failed'] else 'ZTP is still at work on this switch. Scan again when it has finished.')
            post_results[entry['ip']] = 'waiting' if entry['identity_verified'] else 'failed'
            post_action_results[entry['ip']] = actions
        if provisioned_entries:
            with ThreadPoolExecutor(max_workers=10) as executor:
                futures = {executor.submit(post_provision_one, e): e['ip'] for e in provisioned_entries}
                for future in as_completed(futures):
                    ip, status, actions = future.result()
                    post_results[ip] = status
                    post_action_results[ip] = actions
                    # Per-device: base deploys can run for minutes
                    if heartbeat:
                        heartbeat()

        # Update both executed and identity-blocked entries with aggregate state.
        if any(e.get('settings_changed') for e in entries):
            warning = (warning + ' ' + settings_warning).strip()
        for entry in entries:
            if entry['ip'] in post_results:
                actions = post_action_results[entry['ip']]
                base_status = actions.get('base_config')
                if base_status == 'success':
                    entry['post_provision'] = 'deployed'
                elif base_status in ('failed', 'blocked'):
                    entry['post_provision'] = 'failed'
                elif base_status == 'already':
                    entry['post_provision'] = 'already'
                entry['post_provision_overall'] = post_results[entry['ip']]
                entry['post_provision_actions'] = actions

    # Step 6: Write cache
    cache_data = {
        'timestamp': time.time(),
        'discovery_range': disc_range,
        'entries': entries,
    }
    atomic_write_text(DISCOVERY_CACHE_FILE,
                      json.dumps(cache_data, indent=2) + '\n', 0o664)

    return {
        "success": True,
        "entries": entries,
        "scan_type": "subnet",
        "discovery_range": disc_range,
        "total_ips": len(all_ips),
        "reachable": len(reachable_ips),
        "post_provision_results": {
            entry['ip']: (
                entry.get('post_provision_overall') or
                entry.get('post_provision') or 'skipped'
            )
            for entry in entries
            if 'post_results' in dir() and entry['ip'] in post_results
        },
        "post_provision_overall_results": post_results if 'post_results' in dir() else {},
        "post_provision_action_results": post_action_results if 'post_action_results' in dir() else {},
        "would_change": would_change,
        "warning": warning,
    }


def action_subnet_scan():
    """Backward-compatible synchronous endpoint using the shared scan core."""
    try:
        ensure_discovery_jobs_dir()
        with exclusive_file_lock(os.path.join(DISCOVERY_JOBS_DIR, '.scan.lock')):
            result_json(run_subnet_scan(approved=[]))      # no page comes this way, and nobody was asked
    except Exception as exc:
        error_json(str(exc))

def action_get_discovery_cache():
    """Read cached discovery results."""
    never_scanned = {"success": True, "entries": [], "stale": True, "timestamp": 0}
    if not os.path.exists(DISCOVERY_CACHE_FILE):
        result_json(never_scanned)

    try:
        with open(DISCOVERY_CACHE_FILE, 'r') as f:
            data = json.load(f)
        if not data:    # {}: an installation begins with that
            result_json(never_scanned)
        age = time.time() - data.get('timestamp', 0)
        data['success'] = True
        data['stale'] = age > 300  # stale if > 5 minutes
        data['age_seconds'] = int(age)
        result_json(data)
    except Exception as e:
        result_json({"success": True, "entries": [], "stale": True, "timestamp": 0, "error": str(e)})


# ======================== DISCOVERY JOBS ========================

def ensure_discovery_jobs_dir():
    os.makedirs(DISCOVERY_JOBS_DIR, mode=0o2770, exist_ok=True)
    try:
        os.chmod(DISCOVERY_JOBS_DIR, 0o2770)
    except OSError:
        pass


def discovery_job_path(job_id):
    if not re.fullmatch(r'[a-f0-9-]{36}', job_id or ''):
        raise ValueError('Invalid discovery job id')
    return os.path.join(DISCOVERY_JOBS_DIR, f'{job_id}.json')


@contextmanager
def discovery_job_lock(job_id):
    ensure_discovery_jobs_dir()
    lock_path = discovery_job_path(job_id) + '.lock'
    with exclusive_file_lock(lock_path):
        yield


@contextmanager
def discovery_coordinator_lock():
    ensure_discovery_jobs_dir()
    with exclusive_file_lock(os.path.join(DISCOVERY_JOBS_DIR, '.coordinator.lock')):
        yield


def save_discovery_job(job):
    ensure_discovery_jobs_dir()
    path = discovery_job_path(job['id'])
    content = json.dumps(job, indent=2) + '\n'
    atomic_write_text(path, content, 0o664)


def load_discovery_job(job_id):
    path = discovery_job_path(job_id)
    if not os.path.exists(path):
        raise FileNotFoundError('Discovery job not found')
    with open(path, 'r') as handle:
        return json.load(handle)


def _bounded_env_int(name, default, minimum, maximum):
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(maximum, value))


def _remove_completed_discovery_job(job_id, allow_invalid=False):
    """Move one idle completed job out of the live namespace, then delete it."""
    path = discovery_job_path(job_id)
    lock_path = path + '.lock'
    worker_path = path + '.worker.lock'
    job_lock = open(lock_path, 'a+')
    worker_lock = open(worker_path, 'a+')
    tomb = None
    try:
        try:
            fcntl.flock(job_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(worker_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        try:
            job = load_discovery_job(job_id)
        except Exception:
            if not allow_invalid:
                return False
            job = {'complete': True}
        if not job.get('complete'):
            return False
        tomb = os.path.join(
            DISCOVERY_JOBS_DIR, f'.gc-{job_id}-{uuid.uuid4().hex}'
        )
        os.mkdir(tomb, 0o700)
        # Remove the JSON name first. New status readers then fail closed
        # instead of attaching to a half-removed completed job.
        for source in (path, lock_path, worker_path):
            if os.path.lexists(source):
                os.replace(source, os.path.join(tomb, os.path.basename(source)))
        fsync_directory(DISCOVERY_JOBS_DIR)
    finally:
        try:
            fcntl.flock(worker_lock.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            fcntl.flock(job_lock.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        worker_lock.close()
        job_lock.close()
    if tomb:
        shutil.rmtree(tomb, ignore_errors=True)
        fsync_directory(DISCOVERY_JOBS_DIR)
        return True
    return False


def prune_discovery_jobs():
    """Bound completed history and reap old orphan lock/GC artifacts."""
    ensure_discovery_jobs_dir()
    keep_count = _bounded_env_int(
        'NFA_DISCOVERY_JOB_RETENTION_COUNT', 100, 10, 1000
    )
    keep_seconds = _bounded_env_int(
        'NFA_DISCOVERY_JOB_RETENTION_SECONDS', 7 * 86400, 3600, 90 * 86400
    )
    recent_grace = _bounded_env_int(
        'NFA_DISCOVERY_JOB_RECENT_GRACE_SECONDS', 600, 60, 86400
    )
    orphan_grace = _bounded_env_int(
        'NFA_DISCOVERY_JOB_ORPHAN_GRACE_SECONDS', 3600, 300, 7 * 86400
    )
    now = time.time()
    removed = 0
    with exclusive_file_lock(os.path.join(DISCOVERY_JOBS_DIR, '.gc.lock')):
        completed = []
        for name in os.listdir(DISCOVERY_JOBS_DIR):
            match = re.fullmatch(r'([a-f0-9-]{36})\.json', name)
            if not match:
                continue
            path = os.path.join(DISCOVERY_JOBS_DIR, name)
            try:
                job = load_discovery_job(match.group(1))
                if not job.get('complete'):
                    continue
                finished = float(
                    job.get('completed_at') or job.get('created_at') or
                    os.path.getmtime(path)
                )
                completed.append((finished, match.group(1), False))
            except Exception:
                # A freshly written file may be observed between directory
                # enumeration and replace. Only old malformed files are reaped.
                try:
                    if now - os.path.getmtime(path) > orphan_grace:
                        completed.append((0, match.group(1), True))
                except OSError:
                    pass
        completed.sort(reverse=True)
        for index, (finished, job_id, invalid) in enumerate(completed):
            age = now - finished if finished else keep_seconds + 1
            if age < recent_grace:
                continue
            if index < keep_count and age <= keep_seconds:
                continue
            try:
                if _remove_completed_discovery_job(job_id, allow_invalid=invalid):
                    removed += 1
            except PermissionError:
                continue  # locked by a page of an earlier version: a page clears it

        live_ids = {
            match.group(1)
            for name in os.listdir(DISCOVERY_JOBS_DIR)
            if (match := re.fullmatch(r'([a-f0-9-]{36})\.json', name))
        }
        for name in os.listdir(DISCOVERY_JOBS_DIR):
            artifact = os.path.join(DISCOVERY_JOBS_DIR, name)
            lock_match = re.fullmatch(
                r'([a-f0-9-]{36})\.json(?:\.worker)?\.lock', name
            )
            is_old_gc = name.startswith('.gc-')
            if not is_old_gc and (
                not lock_match or lock_match.group(1) in live_ids
            ):
                continue
            try:
                if now - os.path.getmtime(artifact) <= orphan_grace:
                    continue
                if is_old_gc and os.path.isdir(artifact):
                    shutil.rmtree(artifact)
                    removed += 1
                    continue
                handle = open(artifact, 'a+')
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    tomb = os.path.join(
                        DISCOVERY_JOBS_DIR, f'.gc-orphan-{uuid.uuid4().hex}'
                    )
                    os.replace(artifact, tomb)
                except BlockingIOError:
                    continue
                finally:
                    handle.close()
                os.unlink(tomb)
                removed += 1
            except (FileNotFoundError, IsADirectoryError, OSError):
                continue
        if removed:
            fsync_directory(DISCOVERY_JOBS_DIR)
    return removed


def list_discovery_jobs(unfinished_only=False):
    ensure_discovery_jobs_dir()
    prune_discovery_jobs()
    jobs = []
    for name in os.listdir(DISCOVERY_JOBS_DIR):
        match = re.fullmatch(r'([a-f0-9-]{36})\.json', name)
        if not match:
            continue
        try:
            job = load_discovery_job(match.group(1))
        except Exception:
            continue
        if unfinished_only and job.get('complete'):
            continue
        jobs.append(job)
    return jobs


def launch_discovery_worker(job_id):
    env = os.environ.copy()
    for key in ('CONTENT_LENGTH', 'CONTENT_TYPE', 'QUERY_STRING', 'REQUEST_METHOD',
                'PROVISION_UPLOAD_FD'):
        env.pop(key, None)
    proc = subprocess.Popen(
        ['/bin/bash', PROVISION_API_SCRIPT, '--discovery-worker', job_id],
        env=env, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
    )
    return proc.pid


def start_discovery_job(trigger='manual', apply_post_provision=True, *, approval=None):
    with discovery_coordinator_lock():
        active = list_discovery_jobs(unfinished_only=True)
        if active:
            current = max(active, key=lambda item: int(item.get('created_at', 0)))
            if trigger == 'manual' and (current.get('apply_post_provision', True) != apply_post_provision
                                        or apply_post_provision and current.get('approved') != (approval or {}).get('approved')):
                result_json({'success': False, 'error_code': 'discovery_busy',
                             'error': 'A scan with different automatic actions is running. '
                                      'Wait for it to finish and start your scan again.'})
        if apply_post_provision:
            # Check what the operator saw before either launching or joining
            # a job. The implicit range can change independently of nfa.conf.
            try:
                settings, revision = read_nfa_conf_values(with_revision=True)
            except (OSError, UnicodeError) as exc:
                error_json(f'Cannot verify discovery settings: {exc}')
            effective = settings.get('DISCOVERY_RANGE', DISCOVERY_RANGE) or default_discovery_range()
            if approval is not None and (
                not revision or not effective or
                approval.get('settings_revision') != revision or
                approval.get('discovery_range') != effective
            ):
                result_json({'success': False, 'error_code': 'revision_conflict',
                             'error': 'Reload and review the saved discovery range and automatic actions before scanning.'})
            if active and (current.get('settings_revision') != revision or
                           current.get('discovery_range') != effective):
                result_json({'success': False, 'error_code': 'discovery_busy',
                             'error': 'A scan with different settings is running. Wait for it to finish.'})
        if active:
            return current, True
        now = int(time.time())
        job = {
            'id': str(uuid.uuid4()),
            'created_at': now,
            'trigger': trigger,
            'apply_post_provision': bool(apply_post_provision),
            'status': 'queued',
            'complete': False,
            'worker_started_at': now,
            'worker_heartbeat': now,
        }
        if apply_post_provision:
            job.update(settings_revision=revision, discovery_range=effective)
            if (approval or {}).get('approved') is not None:
                job['approved'] = approval['approved']
        with discovery_job_lock(job['id']):
            save_discovery_job(job)
        try:
            launch_discovery_worker(job['id'])
        except Exception as exc:
            with discovery_job_lock(job['id']):
                job['status'] = 'failed'
                job['complete'] = True
                job['completed_at'] = int(time.time())
                job['error'] = 'Could not start discovery worker: ' + str(exc)[:300]
                save_discovery_job(job)
        return job, False


def run_discovery_worker(job_id):
    ensure_discovery_jobs_dir()
    worker = open_worker_lock(discovery_job_path(job_id) + '.worker.lock')
    try:
        try:
            fcntl.flock(worker.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with discovery_job_lock(job_id):
            job = load_discovery_job(job_id)
            if job.get('complete'):
                return
            if job.get('apply_post_provision', True) and job.get('status') != 'queued':
                job.update(status='failed', complete=True, completed_at=int(time.time()),
                           error='Manual scan interrupted. Check device state and start a new scan.')
                save_discovery_job(job)
                return
            job['status'] = 'running'
            job['started_at'] = int(time.time())
            job['worker_heartbeat'] = int(time.time())
            job.pop('worker_error', None)
            job.pop('restart_at', None)
            job.pop('restart_attempts', None)
            save_discovery_job(job)
        try:
            _hb_last = [0.0]

            def refresh_heartbeat():
                # Refresh worker_heartbeat between scan phases (throttled) so
                # a long scan is not misread as stalled and relaunched by the
                # 120s liveness check in discovery-status/schedule.
                now = time.time()
                if now - _hb_last[0] < 30:
                    return
                _hb_last[0] = now
                try:
                    with discovery_job_lock(job_id):
                        current = load_discovery_job(job_id)
                        current['worker_heartbeat'] = int(now)
                        save_discovery_job(current)
                except Exception:
                    pass

            with exclusive_file_lock(os.path.join(DISCOVERY_JOBS_DIR, '.scan.lock')):
                apply = job.get('apply_post_provision', True)
                result = run_subnet_scan(apply, heartbeat=refresh_heartbeat,
                                         approval=job if apply else None, approved=job.get('approved'))
            with discovery_job_lock(job_id):
                job = load_discovery_job(job_id)
                job['status'] = 'success'
                job['complete'] = True
                job['completed_at'] = int(time.time())
                job['worker_heartbeat'] = int(time.time())
                job['result'] = result
                job.pop('error', None)
                save_discovery_job(job)
        except BaseException as exc:
            with discovery_job_lock(job_id):
                job = load_discovery_job(job_id)
                job['status'] = 'failed'
                job['complete'] = True
                job['completed_at'] = int(time.time())
                job['worker_heartbeat'] = int(time.time())
                job['error'] = str(exc)[:500]
                save_discovery_job(job)
    finally:
        try:
            fcntl.flock(worker.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        worker.close()


def action_discovery_start():
    data = {}
    apply_actions = True
    if POST_DATA:
        try:
            data = json.loads(POST_DATA)
            apply_actions = data.get('apply_post_provision', True)
        except Exception:
            error_json('Invalid JSON data')
        if not isinstance(apply_actions, bool):
            error_json('apply_post_provision must be true or false')
    # Nobody has agreed to anything where it is missing: a page that was open over an update sends none
    approved = data.setdefault('approved', [])
    if not (isinstance(approved, list) and len(approved) <= 1500
            and all(isinstance(name, str) and len(name) <= 253 for name in approved)):
        error_json('approved must be a list of hostnames')
    job, reused = start_discovery_job('manual', apply_actions, approval=data)
    result_json({'success': True, 'job': job, 'reused': reused})


def recover_provision_worker(job_id, *, upgrade=False):
    """Reserve a bounded retry for an idle worker without racing other polls."""
    if upgrade:
        path, lock = job_path, upgrade_job_lock
        read, save, launch = load_upgrade_job, save_upgrade_job, launch_upgrade_worker
    else:
        path, lock = discovery_job_path, discovery_job_lock
        read, save, launch = load_discovery_job, save_discovery_job, launch_discovery_worker
    with open_worker_lock(path(job_id) + '.worker.lock') as worker:
        try:
            fcntl.flock(worker.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return read(job_id)
        with lock(job_id):
            job = read(job_id)
            now = int(time.time())
            last = max(int(job.get(key) or 0) for key in
                       ('worker_heartbeat', 'worker_started_at', 'restart_at'))
            if job.get('complete') or not job.get('ready', True) or now - last <= (45 if upgrade else 120):
                return job
            if not upgrade and job.get('apply_post_provision', True):
                # Polling and cron must not authorize a new round of writes.
                job.update(status='failed', complete=True, completed_at=now,
                           error='Manual scan interrupted. Review device state and start a new scan.')
                save(job)
                return job
            attempts = job.get('restart_attempts', 0)
            if attempts >= 3:
                reason = job.get('worker_error') or 'Worker failed to resume after three attempts'
                job['worker_error'] = reason
                if upgrade:
                    for item in job['devices']:
                        if item['status'] in ('queued', 'starting', 'upgrading', 'waiting_reboot'):
                            if item.get('launch_attempted_at'):
                                # Hold the artifacts through the same grace as
                                # an installer whose completion timed out.
                                item.update(status='failed', launch_uncertain=True, error=reason)
                            else:
                                item.update(status='blocked', error=reason)
                    finalize_upgrade_job(job, now)
                else:
                    job.update(status='failed', error=reason, complete=True, completed_at=now)
                save(job)
                return job
            job.update(restart_at=now, restart_attempts=attempts + 1)
            save(job)
    try:
        launch(job_id)
    except Exception as exc:
        with lock(job_id):
            job = read(job_id)
            if not job.get('complete') and job.get('restart_at') == now:
                job['worker_error'] = f'Worker restart {attempts + 1}/3 failed: ' + str(exc)[:300]
                save(job)
    return read(job_id)


def action_discovery_status():
    try:
        data = json.loads(POST_DATA)
        job_id = data.get('job_id', '')
        with discovery_job_lock(job_id):
            job = load_discovery_job(job_id)
    except Exception as exc:
        error_json(str(exc))
    if not job.get('complete'):
        heartbeat = max(int(job.get('worker_heartbeat', 0) or 0),
                        int(job.get('worker_started_at', 0) or 0))
        if time.time() - heartbeat > 120:
            job = recover_provision_worker(job['id'])
    result_json({'success': True, 'job': job})


def action_discovery_active():
    try:
        active = list_discovery_jobs(unfinished_only=True)
    except Exception as exc:
        error_json(str(exc))
    job = max(active, key=lambda item: int(item.get('created_at', 0))) if active else None
    result_json({'success': True, 'job': job})


def default_discovery_range(content=None):
    """Derive a bounded scope from the first active subnet, including its mask."""
    import ipaddress
    try:
        if content is None:
            content = read_dhcp_conf_text()
        scan, _ = _mask_dhcp_comments(content)
        match = re.search(r'(?:^|[;{}])\s*subnet\s+([\d.]+)\s+netmask\s+([\d.]+)\s*\{',
                          scan, re.M)
        if not match:
            return ''
        network = ipaddress.IPv4Network('/'.join(match.groups()))
    except (OSError, ValueError, UnicodeError):
        return ''
    if network.prefixlen == 24:
        # Preserve the existing lab convention only for /24.
        return f'{network[10]}-{network[249]}'
    if network.num_addresses > 1502:
        return ''
    # ip_range_to_list handles host-only expansion, including /31 and /32.
    return str(network)


def discovery_range_available():
    """True when a scan would have a range: DISCOVERY_RANGE or an active dhcpd subnet."""
    if read_nfa_conf_key('DISCOVERY_RANGE', DISCOVERY_RANGE):
        return True
    return bool(default_discovery_range())


def run_discovery_schedule():
    """Cheap once-per-minute due/resume check called outside the browser."""
    try:
        interval = int(read_nfa_conf_key('SCAN_INTERVAL', '300'))
    except ValueError:
        interval = 300
    if interval <= 0:
        return
    active = list_discovery_jobs(unfinished_only=True)
    if active:
        job = max(active, key=lambda item: int(item.get('created_at', 0)))
        heartbeat = max(int(job.get('worker_heartbeat', 0) or 0),
                        int(job.get('worker_started_at', 0) or 0))
        if time.time() - heartbeat > 120:
            recover_provision_worker(job['id'])
        return
    if not discovery_range_available():
        # Nothing was entered and dhcpd.conf has no active subnet: a job could
        # only fail with "No discovery range configured" once a minute.
        return
    last_success = 0
    try:
        with open(DISCOVERY_CACHE_FILE, 'r') as handle:
            last_success = float((json.load(handle) or {}).get('timestamp', 0) or 0)
    except Exception:
        pass
    # A last scan in the future dates from a clock that was ahead.
    if not 0 <= time.time() - last_success < interval:
        # Scheduled discovery is deliberately read-only, but for the empty
        # folders an older NFA left on the switches.  Post-provision
        # actions remain available from an explicit operator-triggered scan,
        # but must never begin merely because cron became active after an
        # install or upgrade.
        start_discovery_job('schedule', False)


def action_save_post_provision():
    """Save post-provision toggle settings."""
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON")

    if not isinstance(data, dict):
        error_json('Expected JSON settings')
    for key in ('auto_base_config', 'auto_ztp_disable', 'auto_set_hostname'):
        if key in data and not isinstance(data[key], bool):
            error_json(f'{key} must be true or false')
    discovery_range = str(data.get('discovery_range', '')).strip() if 'discovery_range' in data else None
    if discovery_range:
        parsed_ips = ip_range_to_list(discovery_range)
        if not parsed_ips or len(parsed_ips) > 1500:
            error_json('Invalid discovery range (maximum 1500 addresses)')
    scan_interval = None
    if 'scan_interval' in data:
        try:
            scan_interval = int(data['scan_interval'])
        except (TypeError, ValueError):
            error_json('Invalid scan interval')
        if scan_interval < 0 or scan_interval > 86400:
            error_json('Scan interval must be between 0 and 86400 seconds')

    updates = {}
    if 'auto_base_config' in data:
        updates['AUTO_BASE_CONFIG'] = 'true' if data['auto_base_config'] else 'false'
    if 'auto_ztp_disable' in data:
        updates['AUTO_ZTP_DISABLE'] = 'true' if data['auto_ztp_disable'] else 'false'
    if 'auto_set_hostname' in data:
        updates['AUTO_SET_HOSTNAME'] = 'true' if data['auto_set_hostname'] else 'false'
    if discovery_range is not None:
        updates['DISCOVERY_RANGE'] = discovery_range
    if scan_interval is not None:
        updates['SCAN_INTERVAL'] = str(scan_interval)

    try:
        if 'settings_revision' in data:
            revision = update_nfa_conf_values(
                updates, expected_revision=data['settings_revision'] or '')
        else:
            # Legacy clients send partial updates without a snapshot.
            revision = update_nfa_conf_values(updates)
    except ValueError as exc:
        result_json({'success': False, 'error_code': 'revision_conflict', 'error': str(exc)})
    except Exception as exc:
        result_json({
            'success': False,
            'error_code': 'write_failed',
            'error': f'Settings were not saved: {exc}',
        })

    result_json({"success": True, "message": "Settings saved", "settings_revision": revision,
                 "discovery_range": discovery_range or default_discovery_range()})

# ======================== ZTP SCRIPT ========================

def ztp_script_snapshot():
    """Only absence is an empty editor. Preserve the revision of the exact bytes read."""
    for path in dict.fromkeys((ZTP_SCRIPT_FILE, os.path.join(WEB_ROOT, 'cumulus-ztp.sh'))):
        try:
            with open(path, 'rb') as handle:
                raw = handle.read()
        except FileNotFoundError:
            continue
        return dict(success=True, file=path, content=raw.decode('utf-8'),
                    revision=hashlib.sha256(raw).hexdigest())
    return dict(success=True, file=ZTP_SCRIPT_FILE, content='', revision='missing')


def action_get_ztp_script():
    try:
        snapshot = ztp_script_snapshot()
    except (OSError, UnicodeError) as exc:
        error_json(f'Cannot load ZTP script: {exc}')
    result_json(snapshot)


def validate_ztp_script_content(content):
    """Reject malformed or non-ZTP Bash before replacing the served script."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError('Script content is empty')
    if '\x00' in content:
        raise ValueError('Script contains a NUL byte')
    if len(content.encode('utf-8')) > 512 * 1024:
        raise ValueError('Script is too large (max 512 KiB)')
    if 'CUMULUS-AUTOPROVISIONING' not in content:
        raise ValueError('Script is missing the CUMULUS-AUTOPROVISIONING marker')
    try:
        check = subprocess.run(
            ['/bin/bash', '--noprofile', '--norc', '-n'],
            input=content, capture_output=True, text=True, timeout=5,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError('Bash syntax validation timed out') from exc
    if check.returncode != 0:
        detail = (check.stderr or check.stdout or 'invalid Bash syntax').strip()
        raise ValueError(detail[-500:])
    return content


def is_current_ztp_template(content):
    """Require executable v2 capabilities, not marker/helper substrings alone."""
    version = re.search(r'NFA_ZTP_TEMPLATE_VERSION=(\d+)', content or '')
    if not version or int(version.group(1)) < 2:
        return False
    # v3 templates additionally carry the selected image filename; v2 scripts
    # (release-derived image URL only) stay valid so deployed ZTP keeps working.
    if int(version.group(1)) >= 3 and not re.search(
        r'^\s*CUMULUS_IMAGE_NAME=', content, re.MULTILINE
    ):
        return False
    required_functions = (
        'get_current_release',
        'is_valid_serial',
        'select_hostname_from_mapping',
        'resolve_hostname',
        'find_config_url',
        'apply_generated_config',
        'init_ztp',
        'main',
    )
    for name in required_functions:
        declaration = re.compile(
            rf'^\s*(?:function\s+{re.escape(name)}\s*(?:\(\))?'
            rf'|{re.escape(name)}\s*\(\s*\))\s*\{{',
            re.MULTILINE,
        )
        if not declaration.search(content):
            return False
    main_guard = re.search(
        r'if\s+\[\[\s*"\$\{BASH_SOURCE\[0\]\}"\s*==\s*"\$0"\s*\]\]'
        r'\s*;?\s*then',
        content,
    )
    main_call = re.search(r'^\s*main\s+"\$@"\s*$', content, re.MULTILINE)
    return bool(main_guard and main_call)


def ztp_script_public_key(content):
    """Return the configured OpenSSH public key, or empty when invalid."""
    key_pattern = re.compile(
        r'^(?:ssh-(?:rsa|ed25519)|ecdsa-sha2-[A-Za-z0-9._-]+'
        r'|sk-(?:ssh-ed25519|ecdsa-sha2-[A-Za-z0-9._-]+)@openssh\.com)'
        r'\s+[A-Za-z0-9+/=]+(?:\s+.*)?$'
    )
    for line in (content or '').splitlines():
        if not re.match(r'^\s*KEY=', line):
            continue
        try:
            fields = shlex.split(line.strip(), posix=True)
        except ValueError:
            return ''
        if len(fields) != 1 or not fields[0].startswith('KEY='):
            return ''
        key = fields[0][4:]
        return key if key_pattern.fullmatch(key) else ''
    return ''


def ztp_script_static_setting(content, name):
    """Read one literal Quick Settings assignment without evaluating Bash."""
    if not re.fullmatch(r'[A-Z][A-Z0-9_]*', name):
        return ''
    assignments = []
    for line in (content or '').splitlines():
        if not re.match(rf'^\s*{re.escape(name)}=', line):
            continue
        try:
            fields = shlex.split(line.strip(), comments=True, posix=True)
        except ValueError:
            return ''
        if len(fields) != 1 or not fields[0].startswith(name + '='):
            return ''
        assignments.append(fields[0].split('=', 1)[1])
    return assignments[0] if len(assignments) == 1 else ''


def rewrite_ztp_image_name(content, image_name):
    """Rewrite the first CUMULUS_IMAGE_NAME assignment to the given value."""
    return re.sub(
        r'^(\s*)CUMULUS_IMAGE_NAME=.*$',
        lambda m: f'{m.group(1)}CUMULUS_IMAGE_NAME="{image_name}"',
        content, count=1, flags=re.MULTILINE,
    )


def bind_ztp_image_name(content):
    """Bind CUMULUS_IMAGE_NAME to the uploaded image matching the ZTP target.

    Uploads keep the client filename verbatim (-mlnx-/custom suffixes), so v3
    templates carry the selected filename instead of deriving the stock -mlx-
    name from the release. Leaves the script untouched when it has no
    CUMULUS_IMAGE_NAME setting (v2/hand-edited), when the current value
    already names a matching uploaded image, or when the target release does
    not identify exactly one uploaded image.
    """
    if not re.search(r'^\s*CUMULUS_IMAGE_NAME=', content or '', re.MULTILINE):
        return content
    target = ztp_script_static_setting(content, 'CUMULUS_TARGET_RELEASE')
    if not target:
        return content
    current = ztp_script_static_setting(content, 'CUMULUS_IMAGE_NAME')
    if (current and image_version_from_name(current) == target
            and resolve_os_image_path(current)):
        return content
    matches = sorted({
        img['name'] for img in list_os_image_objects()
        if img.get('version') == target and valid_os_image_name(img['name'])
    })
    if len(matches) != 1:
        return content
    return rewrite_ztp_image_name(content, matches[0])


def refresh_ztp_image_binding():
    """Best-effort re-bind of the saved ZTP script after an image upload."""
    try:
        # A finishing upload must read the latest selection before deciding
        # whether the saved script needs an automatic binding.
        with upgrade_coordinator_lock():
            if not os.path.exists(ZTP_SCRIPT_FILE):
                return
            with open(ZTP_SCRIPT_FILE, 'r') as f:
                content = f.read()
            updated = bind_ztp_image_name(content)
            if updated != content and ensure_provision_root_link(
                    ztp_script_static_setting(updated, 'CUMULUS_IMAGE_NAME')):
                write_managed_text(ZTP_SCRIPT_FILE, updated, 0o775)
    except Exception:
        pass


def unbind_ztp_image_name(deleted_name):
    """Unbind before deleting the image. Propagate read and write failures.

    A v3 script still bound to the deleted filename would 404 at install
    time, so drop it back to the empty legacy release-derived fallback
    until a new upload re-binds it.
    """
    try:
        with open(ZTP_SCRIPT_FILE, 'r') as f:
            content = f.read()
    except FileNotFoundError:
        return False
    if ztp_script_static_setting(content, 'CUMULUS_IMAGE_NAME') != deleted_name:
        return False
    updated = rewrite_ztp_image_name(content, '')
    if updated == content:
        raise ValueError('Cannot clear the current ZTP binding')
    write_managed_text(ZTP_SCRIPT_FILE, updated, 0o775)
    return True


def hash_ztp_password(password):
    """Return the SHA-512 crypt hash that "chpasswd -e" installs on a switch.

    The password reaches openssl on stdin only: never argv, the environment
    or a log. openssl is already required by the login CGI on every install.
    """
    try:
        raw = password.encode('utf-8')
    except (AttributeError, UnicodeError) as exc:
        raise ValueError('Invalid cumulus password') from exc
    if not raw or any(c in password for c in '\r\n\x00'):
        raise ValueError('Invalid cumulus password')
    # openssl reads at most 256 bytes per line and would hash a silent prefix.
    if len(password) > 128 or len(raw) > 256:
        raise ValueError('The cumulus password is too long (max 128 characters, 256 bytes)')
    # The CGI keeps the request body (this password included) in POST_DATA.
    child_env = {name: value for name, value in os.environ.items()
                 if name != 'POST_DATA'}
    try:
        result = subprocess.run(
            ['openssl', 'passwd', '-6', '-stdin'],
            input=raw + b'\n', capture_output=True, timeout=10, env=child_env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('Could not hash the cumulus password: openssl did not run') from exc
    hashed = (result.stdout or b'').decode('ascii', 'replace').strip()
    if result.returncode != 0 or not re.fullmatch(
            r'\$6\$[A-Za-z0-9./]{1,16}\$[A-Za-z0-9./]{86}', hashed):
        raise ValueError('Could not hash the cumulus password: openssl passwd -6 failed')
    return hashed


def hash_ztp_password_lines(content):
    """Store the literal cumulus password of a ZTP script as a crypt hash.

    cumulus-ztp.sh is served without login, so the managed line
    "echo 'cumulus:<password>' | chpasswd" (the form earlier versions saved)
    becomes "echo 'cumulus:<hash>' | chpasswd -e". Lines that are already
    hashed, belong to another account or are not shell literals are kept.
    A literal cumulus value that is not a crypt hash is refused with "-e".
    """
    def store_hash(match):
        try:
            account = upgrade_literal_shell_word(match.group(2))
        except ValueError:
            return match.group(0)
        if not account.startswith('cumulus:'):
            return match.group(0)
        if match.group(3):
            # "chpasswd -e" installs the value as it is: a clear-text password
            # left there would lock the account and stay readable without login.
            if not re.fullmatch(r'\$[A-Za-z0-9]+\$[A-Za-z0-9./$=,-]+', account[8:]):
                raise ValueError(
                    '"chpasswd -e" needs a crypt hash for cumulus; remove -e to '
                    'have a clear-text password hashed on save')
            return match.group(0)
        if account == 'cumulus:':
            return match.group(0)
        return "%secho 'cumulus:%s' | chpasswd -e" % (
            match.group(1), hash_ztp_password(account[8:]))

    return re.sub(
        r'^([ \t]*)echo[ \t]+(.+?)[ \t]*\|[ \t]*chpasswd([ \t]+-e)?[ \t]*$',
        store_hash, content, flags=re.MULTILINE,
    )


def action_save_ztp_script():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")

    if not isinstance(data, dict) or 'content' not in data:
        result_json({
            'success': False, 'error_code': 'invalid_ztp_script',
            'error': 'ZTP script was not saved: content must be provided',
        })
    content = data.get('content', '')
    try:
        content = validate_ztp_script_content(content)
        # Validate literal Quick Settings servers with the same authority
        # parser as Upgrade. Preserve custom scripts using dynamic settings.
        server = ztp_script_static_setting(content, 'IMAGE_SERVER_HOSTNAME')
        if server and server != '__IMAGE_SERVER_IP__' and '$' not in server and '`' not in server:
            from addressing import normalize_server_ref
            if normalize_server_ref(server).startswith('['):
                raise ValueError('ZTP needs an IPv4 address or hostname with an optional port')
        content = hash_ztp_password_lines(content)
    except ValueError as exc:
        result_json({
            'success': False, 'error_code': 'invalid_ztp_script',
            'error': f'ZTP script was not saved: {exc}',
        })
    selected = data.get('image_name')
    try:
        # Serialize ordinary edits with selection, upload rebinding and deletion.
        with upgrade_coordinator_lock():
            if data.get('revision') != ztp_script_snapshot()['revision']:
                result_json({
                    'success': False, 'error_code': 'revision_conflict',
                    'error': 'ZTP script changed. Copy local edits and reload before saving.',
                })
            target = ztp_script_static_setting(content, 'CUMULUS_TARGET_RELEASE')
            if 'image_name' in data:
                if (not isinstance(selected, str) or not valid_os_image_name(selected)
                        or not resolve_os_image_path(selected)):
                    raise ValueError('The selected OS image is no longer available')
                if not target or image_version_from_name(selected) != target:
                    raise ValueError('The selected OS image does not match the target release')
                content = rewrite_ztp_image_name(content, selected)
                if ztp_script_static_setting(content, 'CUMULUS_IMAGE_NAME') != selected:
                    raise ValueError('The script needs a single CUMULUS_IMAGE_NAME setting')
            else:
                content = bind_ztp_image_name(content)
            image = ztp_script_static_setting(content, 'CUMULUS_IMAGE_NAME')
            if not image and target and re.search(r'^\s*CUMULUS_IMAGE_NAME=', content, re.MULTILINE):
                matches = [item for item in list_os_image_objects()
                           if item.get('version') == target and valid_os_image_name(item['name'])]
                if len(matches) > 1:
                    raise ValueError('Multiple images match the target release. Select one with Use for ZTP.')
            if image and valid_os_image_name(image):
                version = image_version_from_name(image)
                if version and target and version != target:
                    raise ValueError('Image and target release differ. Upload or select the correct image.')
                if not resolve_os_image_path(image) or not ensure_provision_root_link(image):
                    raise ValueError('Cannot publish this OS image. Check for a missing or conflicting web-root file.')
            write_managed_text(ZTP_SCRIPT_FILE, content, 0o775)
    except Exception as exc:
        result_json({
            'success': False, 'error_code': 'write_failed',
            'error': f'ZTP script was not saved: {exc}',
        })

    # The stored script differs from the request once the password is hashed.
    result_json({"success": True, "message": "ZTP script saved", "content": content,
                 "revision": hashlib.sha256(content.encode('utf-8')).hexdigest()})

# ======================== DHCP STATUS ========================

def action_dhcp_service_status():
    """Check if DHCP service is running."""
    running = False
    
    # Try systemctl
    try:
        for svc in ['isc-dhcp-server', 'dhcpd']:
            r = subprocess.run(
                ['systemctl', 'is-active', svc],
                capture_output=True, text=True, timeout=5
            )
            if r.stdout.strip() == 'active':
                running = True
                break
    except Exception:
        pass
    
    if not running:
        # Check if dhcpd process is running
        try:
            r = subprocess.run(['pgrep', '-x', 'dhcpd'], capture_output=True, timeout=5)
            running = r.returncode == 0
        except Exception:
            pass
    
    result_json({"success": True, "running": running})

def _action_dhcp_service_control_locked():
    """Start, stop, or restart DHCP service."""
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    
    action = data.get('action', '')
    if action not in ('start', 'stop', 'restart'):
        error_json(f"Invalid action: {action}")
    
    # Keep native service management unchanged. Docker always uses the guarded
    # direct path so a functioning systemctl cannot bypass its lifecycle checks.
    docker_dhcp_mode = os.environ.get('NFA_DHCP_MODE', '').strip().lower()
    if docker_dhcp_mode not in ('disabled', 'host'):
        for svc in ['isc-dhcp-server', 'dhcpd']:
            if not systemd_has_unit(svc):
                continue
            ok, msg = control_dhcp_unit(svc, action)
            if not ok:
                error_json(msg)
            # Stop also disables (prevent auto-start on boot), Start also enables.
            follow_up = {'stop': 'disable', 'start': 'enable'}.get(action)
            if follow_up:
                subprocess.run(['sudo', 'systemctl', follow_up, svc],
                               capture_output=True, text=True, timeout=10)
                msg += f' & {follow_up}d'
            result_json({"success": True, "message": msg})
    
    # Fallback: direct process management (Docker/non-systemd).
    if action in ('stop', 'restart'):
        kill_command = ['pkill', '-x', 'dhcpd']
        if docker_dhcp_mode not in ('disabled', 'host') or os.geteuid() != 0:
            kill_command.insert(0, 'sudo')
        subprocess.run(kill_command, capture_output=True, timeout=5)
        if action == 'stop':
            for _ in range(50):     # dhcpd ends some milliseconds after the signal
                if not dhcp_is_running():
                    break
                time.sleep(0.1)
            else:
                error_json('dhcpd did not stop')
            try:
                persist_docker_dhcp_desired_state(False)
            except Exception as exc:
                # Avoid a stopped service unexpectedly returning after a
                # recreate when the preference could not be recorded.
                restart_dhcp()
                error_json(f'dhcpd stopped but desired state could not be saved: {exc}')
            result_json({"success": True, "message": "dhcpd stopped"})
    
    if action in ('start', 'restart'):
        ok, msg = restart_dhcp()
        if ok:
            try:
                persist_docker_dhcp_desired_state(True)
            except Exception as exc:
                stop_dhcp_best_effort()
                result_json({"success": False,
                             "error": f'DHCP start rolled back because desired state could not be saved: {exc}',
                             "message": msg})
        result_json({"success": ok, "message": msg, "error": "" if ok else msg})
    
    error_json("Could not control DHCP service")


def action_dhcp_service_control():
    return run_with_dhcp_operation_lock(_action_dhcp_service_control_locked)

# ======================== DHCP POOLS ========================
# Pool 1 is the directly attached pool: it must contain an IPv4 address of the
# single listen interface.  Pool 2..N serve clients in other VLANs and only
# ever see a packet when an external DHCP relay on that VLAN's gateway forwards
# it here; dhcpd then picks the pool by matching giaddr against the sibling
# subnet declaration.  NFA neither configures nor verifies that relay.

MAX_DHCP_POOLS = 8
DHCP_POOL_NAME_MAX_LENGTH = 64
DHCP_POOL_NAME_MARKER = '#NFA pool name='
DHCP_POOL_NAME_MARKER_PATTERN = re.compile(
    r'^\s*#NFA\s+pool\s+name="([^"\r\n]*)"\s*$'
)
DHCP_POOL_NAME_CHARSET = re.compile(r'[A-Za-z0-9 ._-]+')
DEFAULT_DHCP_LEASE_TIME = 172800


def _mask_dhcp_comments(text):
    """Return (scan, plain) copies of a dhcpd.conf with comments blanked out.

    Both keep every original offset.  `scan` also blanks braces and semicolons
    inside quoted strings so block scanning cannot be steered by a value;
    `plain` keeps string contents intact so values can be read back verbatim.
    """
    scan = list(text)
    plain = list(text)
    quote = None
    escaped = False
    in_comment = False
    for index, character in enumerate(text):
        if in_comment:
            if character in '\r\n':
                in_comment = False
            else:
                scan[index] = ' '
                plain[index] = ' '
            continue
        if quote is not None:
            if escaped:
                escaped = False
            elif character == '\\':
                escaped = True
            elif character == quote:
                quote = None
            elif character in '{};':
                scan[index] = ' '
            continue
        if character in '"\'':
            quote = character
        elif character == '#':
            scan[index] = ' '
            plain[index] = ' '
            in_comment = True
    return ''.join(scan), ''.join(plain)


def _iter_dhcp_blocks(scan, start, end):
    """Yield (statement_start, header, body_start, body_end) at one brace level."""
    depth = 0
    statement_start = start
    header = ''
    header_start = start
    body_start = start
    index = start
    while index < end:
        character = scan[index]
        if character == '{':
            if depth == 0:
                header = scan[statement_start:index]
                header_start = statement_start
                body_start = index + 1
            depth += 1
        elif character == '}':
            if depth > 0:
                depth -= 1
                if depth == 0:
                    yield header_start, header, body_start, index
                    statement_start = index + 1
        elif character == ';' and depth == 0:
            statement_start = index + 1
        index += 1


def _dhcp_block_keyword(header):
    fields = header.split()
    return fields[0] if fields else ''


def _read_dhcp_pool_name_marker(text, span_start, span_end):
    """Read the machine-written name marker directly above a subnet block."""
    lines = text[span_start:span_end].splitlines()
    for line in reversed(lines[:-1]):
        if not line.strip():
            continue
        match = DHCP_POOL_NAME_MARKER_PATTERN.match(line)
        return match.group(1).strip() if match else ''
    return ''


def _read_dhcp_subnet_block(plain, header, body_start, body_end):
    """Read one subnet declaration into the pool shape the UI exchanges."""
    match = re.match(
        r'^\s*subnet\s+([\d.]+)\s+netmask\s+([\d.]+)\s*$', header
    )
    if not match:
        return None
    body = plain[body_start:body_end]
    pool = {
        'name': '', 'subnet': match.group(1), 'netmask': match.group(2),
        'range_start': '', 'range_end': '', 'gateway': '', 'dns': '',
        'domain': '', 'provision_url': '',
        'lease_time': str(DEFAULT_DHCP_LEASE_TIME),
    }
    found = re.search(r'\brange\s+([\d.]+)\s+([\d.]+)\s*;', body)
    if found:
        pool['range_start'] = found.group(1)
        pool['range_end'] = found.group(2)
    found = re.search(r'\boption\s+routers\s+([\d.]+)', body)
    if found:
        pool['gateway'] = found.group(1)
    found = re.search(r'\boption\s+domain-name-servers\s+([\d.]+)', body)
    if found:
        pool['dns'] = found.group(1)
    found = re.search(r'\boption\s+domain-name\s+"([^"]*)"', body)
    if found:
        pool['domain'] = found.group(1)
    found = re.search(
        r'\boption\s+cumulus-provision-url\s+(?!code\b)"([^"]*)"', body
    )
    if found:
        pool['provision_url'] = found.group(1)
    found = re.search(r'\boption\s+www-server\s+([\d.]+)\s*;', body)
    if found:
        pool['server_ip'] = found.group(1)
    found = re.search(r'\bdefault-lease-time\s+(\d+)', body)
    if found:
        pool['lease_time'] = found.group(1)
    return pool


def is_packaged_dhcp_sample(content):
    """The sample of the package, as it lies in a new container, or an empty file.

    They serve no network and hold nothing of anybody. One statement more, and
    the file is somebody's own.
    """
    # Every active statement of the sample that Ubuntu and Debian ship.
    sample = {'option domain-name "example.org"',
              'option domain-name-servers ns1.example.org, ns2.example.org',
              'default-lease-time 600', 'max-lease-time 7200',
              'ddns-update-style none', 'log-facility local7'}
    _, plain = _mask_dhcp_comments(content)
    return all(' '.join(statement.split()) in sample
               for statement in plain.split(';') if statement.strip())


def parse_dhcp_pools(content):
    """Parse every DHCP pool out of a dhcpd.conf.  Returns (pools, error).

    Every NFA installation written before multi-pool support nests its single
    subnet one level deeper, inside `shared-network OOB { ... }`.  That wrapper
    is a no-op only while it holds one subnet and carries no options of its
    own, and exactly that shape is unwrapped here.  Any other wrapper may carry
    real same-L2 semantics, so it is reported instead of guessed at: silently
    flattening it would hand out leases from the wrong subnet.
    """
    if not content or not content.strip():
        return [], ''
    scan, plain = _mask_dhcp_comments(content)
    if scan.count('{') != scan.count('}'):
        return [], (
            'This dhcpd.conf has unbalanced braces, so its pools cannot be '
            'read. Fix /etc/dhcp/dhcpd.conf by hand before saving from the '
            'Provision UI.'
        )
    if is_packaged_dhcp_sample(content):
        return [], ''
    # Only the reservation include is regenerated. Other includes can define
    # additional ranges that neither the editor nor its validators can see.
    includes = re.findall(r'(?:^|[;{}])\s*include\s+([^;]+)', scan, re.M | re.I)
    if len(includes) > 1 or any(path.strip() != f'"{get_dhcp_hosts_path()}"'
                                for path in includes):
        return [], 'Unsupported DHCP include. Review the included ranges in dhcpd.conf before editing.'
    # Only the declarations emitted by this editor can be recreated. Older
    # versions emitted a subset, with different indentation and ordering.
    preamble, _ = _mask_dhcp_comments(DHCP_CONF_PREAMBLE)

    def global_items(text):
        cursor = 0
        for start, header, _, end in _iter_dhcp_blocks(text, 0, len(text)):
            yield from text[cursor:start].split(';')
            if _dhcp_block_keyword(header) not in ('subnet', 'shared-network', 'subnet6'):
                yield text[start:end + 1]
            cursor = end + 1
        yield from text[cursor:].split(';')

    allowed_globals = {' '.join(item.split()) for item in global_items(preamble)}
    for item in global_items(scan):
        key = ' '.join(item.split())
        if not key or re.fullmatch(r'include\s+"[^"]+"', key, re.I):
            continue
        if key not in allowed_globals:
            return [], ('Unsupported global DHCP rule, class or reservation. '
                        'Edit dhcpd.conf by hand to preserve custom rules.')
    subnet_bodies = []
    pools = []
    for span_start, header, body_start, body_end in _iter_dhcp_blocks(
        scan, 0, len(scan)
    ):
        keyword = _dhcp_block_keyword(header)
        if keyword == 'subnet6':
            return [], (
                'This dhcpd.conf declares an IPv6 subnet6 block, which the '
                'Provision UI cannot represent. Edit /etc/dhcp/dhcpd.conf by '
                'hand or remove the subnet6 declaration before saving here.'
            )
        if keyword == 'subnet':
            pool = _read_dhcp_subnet_block(
                plain, header, body_start, body_end
            )
            if pool is None:
                return [], (
                    'A subnet declaration in dhcpd.conf could not be read: '
                    f'"{" ".join(header.split())}". Expected '
                    '"subnet <network> netmask <mask> {". Fix it by hand '
                    'before saving from the Provision UI.'
                )
            pool['name'] = _read_dhcp_pool_name_marker(
                content, span_start, body_start
            )
            subnet_bodies.append(scan[body_start:body_end])
            pools.append(pool)
            continue
        if keyword != 'shared-network':
            continue

        nested = list(_iter_dhcp_blocks(scan, body_start, body_end))
        subnets = [item for item in nested
                   if _dhcp_block_keyword(item[1]) == 'subnet']
        wrapper_name = ' '.join(header.split())
        if len(subnets) != 1 or len(nested) != len(subnets):
            return [], (
                f'This dhcpd.conf has a "{wrapper_name}" block holding '
                f'{len(subnets)} subnet declaration(s). A shared-network means '
                '"these subnets are on the same wire", which NFA cannot '
                'express as separate pools. Review /etc/dhcp/dhcpd.conf by '
                'hand and keep one subnet per pool before saving here.'
            )
        subnet_start, subnet_header, subnet_body_start, subnet_body_end = subnets[0]
        outside = (scan[body_start:subnet_start]
                   + scan[subnet_body_end + 1:body_end])
        if outside.strip():
            return [], (
                f'This dhcpd.conf has a "{wrapper_name}" block that sets '
                'options at shared-network scope. Those options apply to every '
                'subnet on that wire and would change meaning if the wrapper '
                'were removed. Review /etc/dhcp/dhcpd.conf by hand before '
                'saving from the Provision UI.'
            )
        pool = _read_dhcp_subnet_block(
            plain, subnet_header, subnet_body_start, subnet_body_end
        )
        if pool is None:
            return [], (
                'A subnet declaration in dhcpd.conf could not be read: '
                f'"{" ".join(subnet_header.split())}". Fix it by hand before '
                'saving from the Provision UI.'
            )
        pool['name'] = (
            _read_dhcp_pool_name_marker(content, subnet_start, subnet_body_start)
            or _read_dhcp_pool_name_marker(content, span_start, body_start)
        )
        subnet_bodies.append(scan[subnet_body_start:subnet_body_end])
        pools.append(pool)

    for index, pool in enumerate(pools):
        if not pool['name']:
            pool['name'] = f'Pool-{index + 1}'
    # One dynamic range per card. A second range, including one in a nested
    # pool, would be lost on the next save and escape reservation checks.
    if len(re.findall(r'(?:^|[;{}])\s*range\s+', scan, re.M)) != sum(
            bool(pool['range_start']) for pool in pools):
        return [], ('Unsupported DHCP ranges. Each subnet may have at most one '
                    'range with explicit start and end addresses. Review dhcpd.conf.')
    # The editor can round-trip one scalar per field. In particular a nested
    # pool may restrict access even if it carries just one range.
    supported = re.compile(
        r'range\s+[\d.]+\s+[\d.]+|(?:default|max)-lease-time\s+\d+|'
        r'option\s+(?:(?:routers|domain-name-servers|www-server)\s+[\d.]+|'
        r'(?:domain-name|cumulus-provision-url|default-url)\s+"[^"]*")')
    for body, pool in zip(subnet_bodies, pools):
        seen = set()
        for statement in body.split(';'):
            statement = statement.strip()
            if not statement:
                continue
            name = tuple(statement.split()[:2 if statement.startswith('option') else 1])
            if name in seen or not supported.fullmatch(statement):
                return [], ('Unsupported DHCP subnet option, pool or range. '
                            'Edit dhcpd.conf by hand to preserve custom rules.')
            seen.add(name)
            # The editor derives these two fields. A different value is a
            # local policy that would otherwise be erased by unrelated edits.
            if name == ('max-lease-time',):
                maximum = statement.split()[1]
                if (len(maximum) > 10 or len(pool['lease_time']) > 10 or
                        int(maximum) != int(pool['lease_time']) * 2):
                    return [], 'Custom max-lease-time in dhcpd.conf. Edit the pool by hand.'
            if name == ('option', 'default-url'):
                try:
                    url = urlparse(pool['provision_url'])
                except ValueError:
                    return [], 'Invalid provision URL in dhcpd.conf.'
                if (not url.netloc or
                        statement.split('"')[1] != f'{url.scheme}://{url.netloc}/'):
                    return [], 'Custom default-url in dhcpd.conf. Edit the pool by hand.'
    return pools, ''


def _with_dhcp_includes(content, depth=5):
    """This dhcpd.conf with the files it includes in their places, all but the one NFA writes."""
    scan, plain = _mask_dhcp_comments(content)
    for include in reversed(list(re.finditer(r'(?:^|(?<=[;{}]))\s*include\s+"([^"]+)"\s*;', scan, re.M | re.I))):
        path = plain[slice(*include.span(1))]
        if path == get_dhcp_hosts_path():
            continue
        if not depth:
            raise ValueError(f'dhcpd.conf includes {path}, more than five files deep.')
        try:
            with open(os.path.join('/', path), 'r', encoding='utf-8', errors='replace') as handle:
                text = handle.read()
        except OSError as exc:
            raise ValueError(f'dhcpd.conf includes {path}, which NFA could not read: {exc.strerror}. Ranges and '
                             'reservations may stand in it, so the web server has to be able to read it.')
        content = f'{content[:include.start()]}\n{_with_dhcp_includes(text, depth - 1)}\n{content[include.end():]}'
    return content


def read_dhcp_networks(content):
    """The pools of a dhcpd.conf for whoever does not write it.  Returns (pools, error).

    A second DNS server, a class or a rule of somebody's own stops the DHCP page,
    which could not write it again.  Inventory only asks which subnet serves an
    address and who else gets it, so there just a subnet or a range that cannot be
    read is a reason to refuse.
    """
    pools, refused = parse_dhcp_pools(content)
    if not refused:
        return pools, ''
    try:
        content = _with_dhcp_includes(content)
    except ValueError as exc:
        return [], str(exc)
    written, plain = _mask_dhcp_comments(content)
    # dhcpd takes its words in any case. Offsets stay as they are.
    scan, plain = (re.sub('[A-Z]+', lambda word: word[0].lower(), text) for text in (written, plain))
    if scan.count('{') != scan.count('}') or any(
            path.strip() != f'"{get_dhcp_hosts_path()}"'.lower()
            for path in re.findall(r'(?:^|[;{}])\s*include\s+([^;]+)', scan, re.M)):
        return [], refused

    def blocks(keyword, start=0, end=len(scan)):
        for block in _iter_dhcp_blocks(scan, start, end):
            if _dhcp_block_keyword(block[1]) == keyword:
                yield block
            else:
                yield from blocks(keyword, *block[2:])

    pools, networks, reserved, own_hosts = [], [], {}, {}
    for span_start, header, body_start, body_end in blocks('subnet'):
        pool = _read_dhcp_subnet_block(plain, header, body_start, body_end)
        try:
            networks.append(ipaddress.IPv4Network(f'{pool["subnet"]}/{pool["netmask"]}', strict=False))
        except (TypeError, ValueError):
            return [], f'This subnet in dhcpd.conf could not be read: "{" ".join(header.split())}". Fix it by hand first.'
        pool.update(name=_read_dhcp_pool_name_marker(content, span_start, body_start) or f'Pool-{len(pools) + 1}',
                    ranges=[], reserved=reserved, own_hosts=own_hosts)
        pools.append(pool)
    # One subnet may have several ranges, also inside a "pool" of it or of its shared-network.
    for text in re.findall(r'(?:^|[;{}])\s*range\s+([^;{}]*)', scan, re.M):
        ends = [word for word in text.split() if word != 'dynamic-bootp']
        try:
            first, last = sorted((ipaddress.IPv4Address(ends[0]), ipaddress.IPv4Address(ends[-1])))
            owner, = [pool for pool, network in zip(pools, networks) if first in network and last in network]
        except (IndexError, ValueError):
            return [], f'This range in dhcpd.conf could not be read: "{" ".join(text.split())}". Fix it by hand first.'
        owner['ranges'].append((first, last))
    # dhcpd goes by the first host of a card, so by one that stands before the file NFA writes
    ours = re.search(r'(?:^|[;{}])\s*include\s', scan, re.M)
    for start, _, body_start, body_end in blocks('host'):
        name = ' '.join(written[start:body_start - 1].split()[1:])
        body = scan[body_start:body_end]
        macs = [':'.join(part.zfill(2) for part in mac.split(':'))
                for mac in re.findall(r'\bhardware\s+ethernet\s+([\da-f:]+)', body)]
        for word in re.split(r'[\s,]+', ' '.join(re.findall(r'\bfixed-address\s+([^;]*)', body))):
            try:
                address = ipaddress.IPv4Address(word)
            except ValueError:
                continue  # A name, which dhcpd asks DNS for
            reserved.setdefault(str(address), []).append((name, macs))
            for mac in macs if not ours or start < ours.start() else ():
                own_hosts.setdefault(mac, []).append((name, address))
    return pools, ''


def read_dhcp_conf_text():
    conf_path = os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf')
    try:
        # dhcpd takes a comment in any encoding.
        with open(conf_path, 'r', encoding='utf-8', errors='replace') as handle:
            return handle.read()
    except FileNotFoundError:
        if os.path.islink(conf_path):
            raise
        return ''
    except PermissionError:
        result = subprocess.run(['sudo', 'cat', conf_path], capture_output=True,
                                text=True, errors='replace', timeout=5)
        if result.returncode:
            raise OSError('Could not read dhcpd.conf')
        return result.stdout


def read_dhcp_pools_from_live_config(editable=True):
    try:
        return (parse_dhcp_pools if editable else read_dhcp_networks)(read_dhcp_conf_text())
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        return [], f'Could not read dhcpd.conf. Nothing was saved. {exc}'


def dhcp_pools_from_parsed(parsed):
    """Convert parsed pools into the shape the shared validators compare.

    A hand-edited file may be missing a gateway or a range, so every field is
    optional here; a subnet that cannot be read at all is left out rather than
    turned into a verdict about someone's reservations.
    """
    pools = []
    for index, entry in enumerate(parsed):
        netmask = str(entry.get('netmask', '')).strip() or '255.255.255.0'
        try:
            network = ipaddress.IPv4Network(
                f'{str(entry.get("subnet", "")).strip()}/{netmask}', strict=False
            )
        except (ipaddress.AddressValueError, ipaddress.NetmaskValueError,
                ValueError):
            continue
        try:
            gateway = ipaddress.IPv4Address(str(entry.get('gateway', '')).strip())
        except ipaddress.AddressValueError:
            gateway = None
        try:
            range_start = ipaddress.IPv4Address(
                str(entry.get('range_start', '')).strip()
            )
            range_end = ipaddress.IPv4Address(
                str(entry.get('range_end', '')).strip()
            )
        except ipaddress.AddressValueError:
            range_start = range_end = None
        pools.append({
            'name': entry.get('name') or f'Pool-{index + 1}',
            'label': f'Pool {index + 1}',
            'network': network,
            'gateway': gateway,
            'server_ip': entry.get('server_ip'),
            'provision_url': entry.get('provision_url', ''),
            'range_start': range_start,
            'range_end': range_end,
            'ranges': entry.get('ranges', ()),
            'reserved': entry.get('reserved', {}),
            'own_hosts': entry.get('own_hosts', {}),
        })
    return pools


def read_live_dhcp_pools(editable=True):
    parsed, error = read_dhcp_pools_from_live_config(editable)
    if error:
        return [], error
    return dhcp_pools_from_parsed(parsed), ''


def annotate_bindings_with_pool(bindings):
    """Label each reservation with the pool whose subnet contains its address."""
    pools, _ = read_dhcp_pools_from_live_config(editable=False)
    networks = []
    for pool in pools:
        try:
            networks.append((
                ipaddress.IPv4Network(f'{pool["subnet"]}/{pool["netmask"]}',
                                      strict=False),
                pool['name'],
            ))
        except (ipaddress.AddressValueError, ipaddress.NetmaskValueError,
                ValueError):
            continue
    for binding in bindings:
        binding['pool'] = ''
        try:
            address = ipaddress.IPv4Address(str(binding.get('ip', '')).strip())
        except ipaddress.AddressValueError:
            continue
        for network, name in networks:
            if address in network:
                binding['pool'] = name
                break
    return bindings


def read_isc_dhcp_interface(*, with_content=False):
    """Read the configured listen interface, INTERFACESv4 first.

    INTERFACESv4 is the key Ubuntu/Debian's isc-dhcp-server actually honours;
    the bare INTERFACES fallback keeps installations written before that fix
    readable until their next save.
    """
    try:
        with open(ISC_DHCP_DEFAULT_FILE, 'r') as handle:
            content = handle.read()
    except FileNotFoundError:
        if with_content and os.path.islink(ISC_DHCP_DEFAULT_FILE):
            raise
        content = ''
    except OSError:
        if with_content:
            raise
        return ''
    interface = ''
    for key in ('INTERFACESv4', 'INTERFACES'):
        match = re.search(
            r'(?m)^\s*' + key + r'\s*=\s*"([^"]*)"\s*$', content
        )
        if match and match.group(1).strip():
            interface = match.group(1).strip().split()[0]
            break
    return (interface, content) if with_content else interface


def render_isc_dhcp_defaults(iface, current=''):
    """Keep local options and only replace the supported IPv4 setting."""
    lines = []
    seen = set()
    for line in current.splitlines(keepends=True):
        if not re.match(r'\s*(?:export\s+)?INTERFACES(?:v[46])?\b', line):
            lines.append(line)
            continue
        match = re.fullmatch(r'\s*(INTERFACES(?:v[46])?)\s*=\s*"([^"]*)"\s*', line)
        if not match or match[1] in seen or (
                match[1] != 'INTERFACESv6' and len(match[2].split()) > 1):
            raise ValueError('Review custom listen interfaces in isc-dhcp-server before saving.')
        seen.add(match[1])
        if match[1] == 'INTERFACESv6':
            lines.append(line)
        elif match[1] == 'INTERFACESv4':
            lines.append(f'INTERFACESv4="{iface}"\n')
    if lines and not lines[-1].endswith('\n'):
        lines.append('\n')
    if 'INTERFACESv4' not in seen:
        lines.append(f'INTERFACESv4="{iface}"\n')
    if 'INTERFACESv6' not in seen:
        lines.append('INTERFACESv6=""\n')
    return ''.join(lines)


def interface_ipv4_addresses(iface=None):
    """Return (addresses, enumerated) for one interface or the entire host.

    `enumerated` is False only when the address list could not be read at all,
    so a host without an `ip` binary is not told its pool is misconfigured.
    """
    try:
        command = ['ip', '-4', '-o', 'addr', 'show']
        if iface:
            command.extend(['dev', iface])
        result = subprocess.run(command,
                                capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return [], False
    if result.returncode != 0:
        return [], False
    addresses = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        try:
            addresses.append(ipaddress.IPv4Interface(fields[3]).ip)
        except (ipaddress.AddressValueError, ValueError):
            continue
    return addresses, True


def sanitize_dhcp_pool_name(value, fallback):
    """Validate a pool name for the marker comment it is written into.

    The value lands in a `#NFA pool name="..."` line, so an unescaped
    newline would let an operator inject arbitrary dhcpd directives under it.
    """
    name = str(value or '').strip()
    if not name:
        return fallback
    if len(name) > DHCP_POOL_NAME_MAX_LENGTH:
        raise ValueError(
            f'Pool name must be at most {DHCP_POOL_NAME_MAX_LENGTH} characters'
        )
    if not DHCP_POOL_NAME_CHARSET.fullmatch(name):
        raise ValueError(
            'Pool name may only contain letters, digits, spaces, "-", "_" '
            'and "."'
        )
    return name


def normalize_dhcp_pool(payload, index, runtime_server_ip=None):
    """Validate one submitted pool and resolve everything generation needs."""
    if not isinstance(payload, dict):
        raise ValueError(f'Pool {index + 1} is not a valid object')
    label = f'Pool {index + 1}'
    name = sanitize_dhcp_pool_name(payload.get('name'), f'Pool-{index + 1}')

    subnet_text = str(payload.get('subnet', '')).strip()
    netmask_text = str(payload.get('netmask', '255.255.255.0')).strip() \
        or '255.255.255.0'
    if not subnet_text:
        raise ValueError(f'{label} ("{name}") requires a subnet')
    network = ipaddress.IPv4Network(f'{subnet_text}/{netmask_text}', strict=False)
    if str(network.network_address) != subnet_text:
        raise ValueError(
            f'{label} ("{name}") subnet must be the network address '
            f'({network.network_address})'
        )
    # A management network without a router has no gateway. Nor has every one a DNS server or a domain:
    # what stays empty here is not sent.
    gateway_text = str(payload.get('gateway', '')).strip()
    gateway = ipaddress.IPv4Address(gateway_text) if gateway_text else None
    if gateway and (gateway not in network or gateway in (network.network_address,
                                                          network.broadcast_address)):
        raise ValueError(
            f'{label} ("{name}") gateway must be a usable address inside '
            f'{network}'
        )
    dns_text = str(payload.get('dns', '')).strip()
    dns = ipaddress.IPv4Address(dns_text) if dns_text else None
    range_start_text = str(payload.get('range_start', '')).strip()
    range_end_text = str(payload.get('range_end', '')).strip()
    if bool(range_start_text) != bool(range_end_text):
        raise ValueError(
            f'{label} ("{name}") dynamic range start and end must be set together'
        )
    range_start = range_end = None
    if range_start_text:
        range_start = ipaddress.IPv4Address(range_start_text)
        range_end = ipaddress.IPv4Address(range_end_text)
        if range_start not in network or range_end not in network:
            raise ValueError(
                f'{label} ("{name}") dynamic range must stay inside {network}'
            )
        if range_start in (network.network_address, network.broadcast_address) or \
           range_end in (network.network_address, network.broadcast_address):
            raise ValueError(
                f'{label} ("{name}") dynamic range cannot use network or '
                'broadcast addresses'
            )
        if int(range_start) > int(range_end):
            raise ValueError(
                f'{label} ("{name}") dynamic range start must not be after '
                'range end'
            )
    lease_time = int(str(payload.get('lease_time', DEFAULT_DHCP_LEASE_TIME)).strip()
                     or DEFAULT_DHCP_LEASE_TIME)
    if lease_time < 60 or lease_time > 31536000:
        raise ValueError(
            f'{label} ("{name}") lease time must be between 60 and 31536000 '
            'seconds'
        )
    domain = str(payload.get('domain', '')).strip()
    if len(domain) > 253 or not re.fullmatch(r'[A-Za-z0-9.-]*', domain):
        raise ValueError(f'{label} ("{name}") has an invalid DHCP domain name')

    # An empty URL is the switch that turns provisioning off for this pool, so
    # it is never filled in here: options 72, 114 and 239 are then all omitted.
    provision_url = str(payload.get('provision_url', '')).strip()
    server_ip = None
    server_base_url = ''
    if provision_url:
        try:
            parsed_url = urlparse(provision_url)
            # Access .port even when no runtime server address is configured.
            if parsed_url.port == 0 or parsed_url.netloc.endswith(':'):
                raise ValueError('invalid port')
        except ValueError as exc:
            raise ValueError(f'{label} ("{name}") has an invalid provision URL or port') from exc
        if (parsed_url.scheme not in ('http', 'https') or not parsed_url.hostname
                or re.search(r'[\s\x00-\x1f\x7f"\\]', provision_url)):
            raise ValueError(
                f'{label} ("{name}") provision URL must be an absolute HTTP or '
                'HTTPS URL'
            )
        try:
            server_ip = ipaddress.IPv4Address(parsed_url.hostname)
        except ipaddress.AddressValueError:
            # Keep the operator's DNS URL intact, but DHCP option 72 requires
            # a concrete IPv4 address.
            try:
                server_ip = ipaddress.IPv4Address(
                    socket.gethostbyname(parsed_url.hostname)
                )
            except (OSError, ipaddress.AddressValueError) as exc:
                raise ValueError(
                    f'{label} ("{name}") provision URL hostname does not '
                    f'resolve to IPv4: {parsed_url.hostname}'
                ) from exc
        if runtime_server_ip is not None and server_ip != runtime_server_ip:
            resolved_addresses = {str(server_ip)}
            try:
                resolved_addresses.update(
                    item[4][0] for item in socket.getaddrinfo(
                        parsed_url.hostname, parsed_url.port or 80,
                        socket.AF_INET, socket.SOCK_STREAM,
                    )
                )
            except (OSError, ValueError):
                pass
            if str(runtime_server_ip) not in resolved_addresses:
                raise ValueError(
                    f'{label} ("{name}") provision URL must resolve to Docker '
                    f'PROVISION_SERVER_IP ({runtime_server_ip})'
                )
            server_ip = runtime_server_ip
        server_base_url = f'{parsed_url.scheme}://{parsed_url.netloc}/'
        if gateway is None and server_ip not in network:
            raise ValueError(
                f'{label} ("{name}") needs a gateway: NFA ({server_ip}) is outside '
                f'{network}, and a switch without one cannot reach it'
            )

    return {
        'name': name, 'label': label, 'network': network, 'gateway': gateway,
        'dns': dns, 'range_start': range_start, 'range_end': range_end,
        'lease_time': lease_time, 'domain': domain,
        'provision_url': provision_url, 'server_ip': server_ip,
        'server_base_url': server_base_url,
    }


def normalize_dhcp_pools(payloads, runtime_server_ip=None):
    if not isinstance(payloads, list) or not payloads:
        raise ValueError('At least one DHCP pool is required')
    if len(payloads) > MAX_DHCP_POOLS:
        raise ValueError(f'At most {MAX_DHCP_POOLS} DHCP pools are supported')
    pools = [normalize_dhcp_pool(payload, index, runtime_server_ip)
             for index, payload in enumerate(payloads)]
    for first in range(len(pools)):
        for second in range(first + 1, len(pools)):
            if pools[first]['network'].overlaps(pools[second]['network']):
                raise ValueError(
                    f'{pools[first]["label"]} ("{pools[first]["name"]}") '
                    f'{pools[first]["network"]} overlaps '
                    f'{pools[second]["label"]} ("{pools[second]["name"]}") '
                    f'{pools[second]["network"]}'
                )
    return pools


def validate_primary_pool_is_directly_attached(pools, iface):
    """Pool 1 must own an address on the listen interface.

    `dhcpd -t` performs no network operation and a save made while the service
    is stopped never exercises interface binding, so nothing else in the save
    path would notice that Pool 1 stopped being local.
    """
    addresses, enumerated = interface_ipv4_addresses(iface)
    if not enumerated:
        raise ValueError(f'Could not verify the IPv4 addresses of listen interface {iface}. Retry before saving.')
    primary = pools[0]
    if not addresses:
        raise ValueError(
            f'Listen interface {iface} has no IPv4 address, so '
            f'{primary["label"]} ("{primary["name"]}") cannot be directly '
            'attached. Address the interface first, or select another one.'
        )
    if any(address in primary['network'] for address in addresses):
        return
    raise ValueError(
        f'{primary["label"]} ("{primary["name"]}") {primary["network"]} does '
        f'not contain any IPv4 address of the listen interface {iface} '
        f'({", ".join(str(address) for address in addresses)}). Pool 1 is the '
        'directly attached pool; add a relayed pool for subnets that reach '
        'NFA through a DHCP relay.'
    )


def _binding_is_dhcp_managed(binding):
    return bool(binding.get('dhcp', True))


def _binding_address(binding):
    try:
        return ipaddress.IPv4Address(str(binding.get('ip', '')).strip())
    except ipaddress.AddressValueError:
        return None


def _describe_bindings(entries):
    # The first ones: a wrong subnet can concern every switch of the fabric.
    more = f' and {len(entries) - 10} more' if len(entries) > 10 else ''
    return ', '.join(
        f'{hostname or "(unnamed)"} ({address})' for hostname, address in entries[:10]
    ) + more


def dhcp_server_addresses(pools):
    """All local IPv4 and advertised provisioning addresses across pools."""
    from urllib.parse import urlsplit
    local, enumerated = interface_ipv4_addresses()
    if not enumerated:
        raise ValueError('Could not verify local IPv4 addresses. DHCP changes were not applied.')
    addresses = set(local)
    candidates = [os.environ.get('PROVISION_SERVER_IP')]
    for pool in pools:
        candidates.append(pool.get('server_ip'))
        # Older configurations may specify just the literal ZTP URL.
        if pool.get('provision_url'):
            try:
                candidates.append(urlsplit(pool['provision_url']).hostname)
            except ValueError:
                pass
    for value in candidates:
        if value:
            try:
                addresses.add(ipaddress.IPv4Address(str(value)))
            except ipaddress.AddressValueError:
                continue
    return addresses


def validate_bindings_against_pools(bindings, pools):
    """Check the final reservation set against the final pool set.

    Returns a list of actionable errors.  Records with DHCP disabled are exempt:
    monitored supplements are legitimately outside every pool.  An address that
    lands in no pool, or inside a pool's dynamic range, is not a syntax error —
    dhcpd accepts it and then never serves it.
    """
    if not pools:
        return []
    try:
        servers = dhcp_server_addresses(pools)
    except ValueError as exc:
        return [str(exc)]
    orphans = []
    conflicts = []
    twice = []
    for binding in bindings:
        if not _binding_is_dhcp_managed(binding):
            continue
        address = _binding_address(binding)
        if address is None:
            continue
        hostname = str(binding.get('hostname', '')).strip()
        owners = [pool for pool in pools if address in pool['network']]
        if len(owners) != 1:
            orphans.append((hostname, address))
            continue
        pool = owners[0]
        # dhcpd offers a MAC the address of the first host that has one in this network.
        mac = str(binding.get('mac') or '').strip().lower()
        own = [f'host {name} with {other}' for name, other in pool.get('own_hosts', {}).get(mac, ())
               if other in pool['network']]
        if own:
            twice.append(f'{hostname} ({address}): {", ".join(own)}')
            continue
        reason = ''
        others = [name for name, macs in pool.get('reserved', {}).get(str(address), ()) if mac not in macs]
        if address == pool['network'].network_address:
            reason = 'is the network address of'
        elif address == pool['network'].broadcast_address:
            reason = 'is the broadcast address of'
        elif pool['gateway'] is not None and address == pool['gateway']:
            reason = 'is the gateway of'
        elif address in servers:
            reason = 'is a server or interface address in'
        elif pool['range_start'] is not None and \
                int(pool['range_start']) <= int(address) <= int(pool['range_end']):
            reason = 'is inside the dynamic range of'
        elif any(first <= address <= last for first, last in pool.get('ranges', ())):
            reason = 'is inside a dynamic range of'
        elif others:
            reason = f'is reserved in dhcpd.conf for {others[0]} in'
        if reason:
            conflicts.append(
                f'{hostname or "(unnamed)"} ({address}) {reason} '
                f'{pool["label"]} ("{pool["name"]}")'
            )

    errors = []
    if orphans:
        errors.append(
            'These DHCP reservations are outside every configured pool: '
            f'{_describe_bindings(orphans)}. Add a pool that covers them, '
            'change their addresses, or turn DHCP off for them in Inventory.'
        )
    if conflicts:
        errors.append(
            'These DHCP reservations collide with a pool address: '
            + '; '.join(conflicts[:10])
            + (f' and {len(conflicts) - 10} more' if len(conflicts) > 10 else '')
            + '. Change the address or the pool range.'
        )
    if twice:
        errors.append(
            'dhcpd.conf has a reservation of its own for the MAC of these devices, and dhcpd '
            'would go by that one: ' + '; '.join(twice[:10])
            + (f' and {len(twice) - 10} more' if len(twice) > 10 else '')
            + '. Remove it from dhcpd.conf first.'
        )
    return errors


def validate_removed_pools(live_pools, pools, bindings):
    """Refuse to drop a pool that still serves reservations."""
    kept = {pool['network'] for pool in pools}
    errors = []
    for live in live_pools:
        network = live['network']
        if network in kept:
            continue
        affected = []
        for binding in bindings:
            if not _binding_is_dhcp_managed(binding):
                continue
            address = _binding_address(binding)
            if address is not None and address in network:
                affected.append((str(binding.get('hostname', '')).strip(), address))
        if affected:
            errors.append(
                f'Pool "{live["name"]}" ({network}) cannot be removed while '
                f'these DHCP reservations use it: {_describe_bindings(affected)}. '
                'Remove them from Inventory or move them into a pool you keep.'
            )
    return errors


def validate_pool_protected_addresses(pools, hosts_content):
    """Reject a dynamic range that covers an address dhcpd must not hand out.

    `dhcpd -t` accepts a reservation inside a dynamic pool, so the range could
    otherwise assign the gateway, the provisioning server or another device's
    fixed address to an unrelated client.  Each check is scoped to the pool the
    address belongs to; a reservation in one pool must not block another's range.
    """
    servers = dhcp_server_addresses(pools)
    reservations = []
    active, _ = _mask_dhcp_comments(hosts_content)
    for address in re.findall(r'\bfixed-address\s+([0-9.]+)\s*;', active, re.I):
        try:
            reservations.append(ipaddress.IPv4Address(address))
        except ipaddress.AddressValueError:
            continue
    for pool in pools:
        if pool['range_start'] is None:
            continue
        pool_start, pool_end = int(pool['range_start']), int(pool['range_end'])
        protected = {str(ip): 'server or interface' for ip in servers if ip in pool['network']}
        if pool['gateway'] is not None:
            protected[str(pool['gateway'])] = 'gateway'
        for reserved in reservations:
            if reserved in pool['network']:
                protected[str(reserved)] = 'fixed reservation'
        overlaps = [
            f'{address} ({role})' for address, role in protected.items()
            if pool_start <= int(ipaddress.IPv4Address(address)) <= pool_end
        ]
        if overlaps:
            raise ValueError(
                f'{pool["label"]} ("{pool["name"]}") dynamic range overlaps '
                'protected address(es): ' + ', '.join(overlaps)
            )


DHCP_CONF_PREAMBLE = """# /etc/dhcp/dhcpd.conf - Generated by NFA

ddns-update-style none;
authoritative;
log-facility local7;

option www-server code 72 = ip-address;
option default-url code 114 = text;
option cumulus-provision-url code 239 = text;
option space onie code width 1 length width 1;
option onie.installer_url code 1 = text;
option onie.updater_url   code 2 = text;
option onie.machine       code 3 = text;
option onie.arch          code 4 = text;
option onie.machine_rev   code 5 = text;

option space vivso code width 4 length width 1;
option vivso.onie code 42623 = encapsulate onie;
option vivso.iana code 0 = string;
option op125 code 125 = encapsulate vivso;

class "onie-vendor-classes" {
  match if substring(option vendor-class-identifier, 0, 11) = "onie_vendor";
  option vivso.iana 01:01:01;
}
"""


def render_dhcp_conf(pools, hosts_path):
    """Render dhcpd.conf with one sibling top-level subnet block per pool.

    The blocks are deliberately not wrapped in a `shared-network`: that would
    tell dhcpd the subnets share a wire and let it answer a relayed request
    from the wrong pool.
    """
    blocks = []
    for pool in pools:
        lines = [f'{DHCP_POOL_NAME_MARKER}"{pool["name"]}"',
                 f'subnet {pool["network"].network_address} netmask '
                 f'{pool["network"].netmask} {{']
        if pool['range_start'] is not None:
            lines.append(f'  range {pool["range_start"]} {pool["range_end"]};')
        else:
            lines.append('  # range not configured')
        if pool['gateway'] is not None:
            lines.append(f'  option routers {pool["gateway"]};')
        if pool['domain']:
            lines.append(f'  option domain-name "{pool["domain"]}";')
        if pool['dns'] is not None:
            lines.append(f'  option domain-name-servers {pool["dns"]};')
        if pool['provision_url']:
            # Options 72 and 114 drive ONIE's network install discovery, so a
            # pool that does not provision must not advertise them either.
            lines.append(f'  option www-server {pool["server_ip"]};')
            lines.append(f'  option default-url "{pool["server_base_url"]}";')
            lines.append(
                f'  option cumulus-provision-url "{pool["provision_url"]}";'
            )
        lines.append(f'  default-lease-time {pool["lease_time"]};')
        lines.append(f'  max-lease-time     {pool["lease_time"] * 2};')
        lines.append('}')
        blocks.append('\n'.join(lines) + '\n')

    sections = [DHCP_CONF_PREAMBLE] + blocks + [f'include "{hosts_path}";\n']
    return '\n'.join(sections)


def dhcp_config_revision(content, interface, defaults=''):
    return 'sha256:' + hashlib.sha256(
        (interface + '\0' + defaults + '\0' + content).encode('utf-8')
    ).hexdigest()


def action_get_dhcp_config():
    """Read dhcpd.conf and isc-dhcp-server defaults, return parsed settings."""
    try:
        with open(INVENTORY_LOCK_FILE, 'a+') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH)
            content = read_dhcp_conf_text()
            iface, defaults = read_isc_dhcp_interface(with_content=True)
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        error_json(f'Could not load DHCP configuration. Reload before editing. {exc}')
    pools, config_error = parse_dhcp_pools(content)
    count_free_addresses(pools)

    # The flat keys mirror pool 1 so a page loaded before multi-pool support
    # still shows the primary pool instead of nothing.
    primary = pools[0] if pools else {}
    config = {
        'subnet': primary.get('subnet', ''),
        'netmask': primary.get('netmask', ''),
        'range_start': primary.get('range_start', ''),
        'range_end': primary.get('range_end', ''),
        'gateway': primary.get('gateway', ''),
        'dns': primary.get('dns', ''),
        'domain': primary.get('domain', ''),
        'provision_url': primary.get('provision_url', ''),
        'lease_time': primary.get('lease_time', str(DEFAULT_DHCP_LEASE_TIME)),
        'interface': iface or 'eth0',
        'revision': dhcp_config_revision(content, iface, defaults),
    }

    # List network interfaces with every IPv4 address they carry: the relay
    # target shown on a relayed pool card is derived from the address that
    # falls inside pool 1, not from a generic first-match guess.
    interfaces = []
    try:
        r = subprocess.run(['ip', '-4', '-o', 'addr', 'show'], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            by_name = {}
            for line in r.stdout.strip().split('\n'):
                parts = line.split()
                if len(parts) < 4:
                    continue
                iface_name = parts[1]
                ip_cidr = parts[3]  # e.g. 192.168.100.200/24
                if iface_name == 'lo':
                    continue
                entry = by_name.get(iface_name)
                if entry is None:
                    entry = {'name': iface_name, 'ip': ip_cidr.split('/')[0],
                             'ips': []}
                    by_name[iface_name] = entry
                    interfaces.append(entry)
                entry['ips'].append(ip_cidr)
    except Exception:
        pass
    
    # Read discovery range and post-provision settings from nfa.conf
    try:
        settings, settings_revision = read_nfa_conf_values(with_revision=True)
    except (OSError, UnicodeError):
        # Keep DHCP independently usable but never authorize a Discovery save
        # against guessed defaults after a failed read.
        settings, settings_revision = {}, None
    configured_range = settings.get('DISCOVERY_RANGE', '')
    discovery_range = configured_range
    # Auto-generate default from subnet if empty
    if not discovery_range:
        discovery_range = default_discovery_range(content)
    
    # Scan interval (default 300 = 5 min)
    scan_interval_str = settings.get('SCAN_INTERVAL', '300')
    try:
        scan_interval = int(scan_interval_str)
    except ValueError:
        scan_interval = 300
    
    result_json({
        "success": True,
        "pools": pools,
        "max_pools": MAX_DHCP_POOLS,
        "config_error": config_error,
        "interfaces": interfaces,
        "discovery_range": discovery_range,
        "configured_discovery_range": configured_range,
        "settings_revision": settings_revision,
        "auto_base_config": settings.get('AUTO_BASE_CONFIG', 'true') == 'true',
        "auto_ztp_disable": settings.get('AUTO_ZTP_DISABLE', 'true') == 'true',
        "auto_set_hostname": settings.get('AUTO_SET_HOSTNAME', 'true') == 'true',
        "scan_interval": scan_interval,
        **config
    })

def _action_save_dhcp_config_locked():
    """Validate, activate and verify DHCP configuration transactionally."""
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")

    try:
        if not isinstance(data, dict):
            raise ValueError('Expected JSON settings')
        for key in ('auto_base_config', 'auto_ztp_disable', 'auto_set_hostname'):
            if key in data and not isinstance(data[key], bool):
                raise ValueError(f'{key} must be true or false')
        iface = str(data.get('interface', '')).strip()
        if not iface or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,64}', iface):
            raise ValueError('Invalid DHCP listen interface')
        interface_names = set()
        link_result = subprocess.run(['ip', '-o', 'link', 'show'], capture_output=True,
                                     text=True, timeout=5)
        if link_result.returncode == 0:
            for line in link_result.stdout.splitlines():
                match = re.match(r'^\d+:\s+([^:@]+)', line)
                if match:
                    interface_names.add(match.group(1))
        if interface_names and iface not in interface_names:
            raise ValueError(f'DHCP interface does not exist: {iface}')

        docker_dhcp_mode = os.environ.get('NFA_DHCP_MODE', '').strip().lower()
        runtime_iface = os.environ.get('DHCP_INTERFACE', '').strip()
        runtime_server_ip = None
        if docker_dhcp_mode == 'host':
            if not runtime_iface:
                raise ValueError('Docker DHCP host mode is missing DHCP_INTERFACE')
            if iface != runtime_iface:
                raise ValueError(
                    f'Docker DHCP host mode is bound to interface {runtime_iface}'
                )
            try:
                runtime_server_ip = ipaddress.IPv4Address(
                    os.environ.get('PROVISION_SERVER_IP', '').strip()
                )
            except ipaddress.AddressValueError as exc:
                raise ValueError(
                    'Docker DHCP host mode is missing a valid PROVISION_SERVER_IP'
                ) from exc

        pool_payloads = data.get('pools')
        if pool_payloads is None:
            # A page cached from before multi-pool support submits the flat
            # single-pool shape.  Accepting it while the server has more pools
            # would silently delete them.
            live_pool_count = len(read_dhcp_pools_from_live_config()[0])
            if live_pool_count > 1:
                raise ValueError(
                    f'This page is out of date: the server has {live_pool_count} '
                    'DHCP pools but the request carries one. Reload Provision '
                    'and save again.'
                )
            pool_payloads = [{
                key: data.get(key, '') for key in (
                    'name', 'subnet', 'netmask', 'range_start', 'range_end',
                    'gateway', 'dns', 'domain', 'provision_url', 'lease_time',
                )
            }]
        pools = normalize_dhcp_pools(pool_payloads, runtime_server_ip)
        validate_primary_pool_is_directly_attached(pools, iface)

        discovery_range = str(data.get('discovery_range', '')).strip()
        if discovery_range:
            discovery_ips = ip_range_to_list(discovery_range)
            if not discovery_ips or len(discovery_ips) > 1500:
                raise ValueError('Invalid discovery range (maximum 1500 addresses)')
    except (ValueError, ipaddress.AddressValueError, ipaddress.NetmaskValueError) as exc:
        error_json(str(exc))
    except Exception as exc:
        error_json(f'DHCP configuration validation failed: {exc}')

    # Find hosts include path
    hosts_path = get_dhcp_hosts_path()
    conf = render_dhcp_conf(pools, hosts_path)
    conf_path = os.environ.get('DHCP_CONF_FILE', '/etc/dhcp/dhcpd.conf')
    isc_default = ISC_DHCP_DEFAULT_FILE

    # Inventory Save updates the included hosts file.  Lock before reading it
    # so validation, snapshots, activation and rollback are one serializable
    # transaction with inventory edits.
    with open(INVENTORY_LOCK_FILE, 'a+') as inventory_lock:
        try:
            os.chmod(INVENTORY_LOCK_FILE, 0o664)
        except OSError:
            pass
        # Bounded in production; standalone test extraction runs this function
        # without the helper against an uncontended lock, where plain flock is
        # equivalent.
        if 'flock_inventory_exclusive' in globals():
            flock_inventory_exclusive(inventory_lock)
        else:
            fcntl.flock(inventory_lock.fileno(), fcntl.LOCK_EX)

        try:
            live_iface, defaults = read_isc_dhcp_interface(with_content=True)
            if 'revision' in data and data['revision'] != dhcp_config_revision(
                    read_dhcp_conf_text(), live_iface, defaults):
                raise ValueError('DHCP configuration changed on the server. Reload before saving.')
            isc_content = render_isc_dhcp_defaults(iface, defaults)
            live_pools, live_pools_error = read_live_dhcp_pools()
            if live_pools_error:
                raise ValueError(live_pools_error)
            # The editor derives option 72 from the URL. It has no control
            # for a separate ONIE server, so never silently overwrite one.
            by_network = {pool['network']: pool for pool in pools}
            for live in live_pools:
                address = live.get('server_ip')
                if not address:
                    continue
                host = urlparse(live['provision_url']).hostname
                candidate = by_network.get(live['network'])
                # The server belongs to the old URL's host, regardless of path.
                # Reuse the resolution from validation for an unchanged host
                # (including the configured address in Docker host mode).
                expected = host
                if candidate and urlparse(candidate['provision_url']).hostname == host:
                    expected = str(candidate['server_ip'])
                elif host and not re.fullmatch(r'[\d.]+', host):
                    try:
                        expected = socket.gethostbyname(host)
                    except (OSError, UnicodeError) as exc:
                        raise ValueError(
                            f'Cannot verify the current www-server (option 72) for {host}. '
                            'Check DNS or update dhcpd.conf by hand.') from exc
                if expected != address:
                    raise ValueError(
                        f'Custom www-server (option 72) {address} on {live["network"]}. '
                        'Edit dhcpd.conf by hand to preserve the ONIE server.')

            # Regenerate the reservations here too, so a file still carrying the
            # legacy `group { }` header converges on the flat shape whichever save
            # path runs first.
            bindings, source = dhcp_hosts_bindings_unlocked(with_source=True)
            hosts_content, _ = generate_dhcp_hosts(bindings)
            replaced = []
            try:
                with open(hosts_path, 'r') as current_hosts:
                    live_hosts = current_hosts.read()
            except FileNotFoundError:
                live_hosts = None
            if live_hosts is not None and (source == 'inventory' or not bindings):
                others, replaced, own_scan = foreign_dhcp_hosts(live_hosts, bindings, bindings)
                names = {row['hostname'] for row in bindings if has_dhcp_reservation(row)}
                actual, _ = generate_dhcp_hosts([row for row in parse_dhcp_hosts(
                    hosts_path, names={name.lower() for name in names}) if row['hostname'] in names])
                if (sorted(actual.splitlines()) == sorted(hosts_content.splitlines()) and not replaced
                        and not re.search(r'\bgroup\s*\{|\boption\s+(?:www-server|default-url|'
                                          r'cumulus-provision-url|onie\.)', own_scan, re.I)):
                    # The same reservations: leave the file alone. A new list in the
                    # open Inventory could not be saved any more ("changed on the server").
                    hosts_content = live_hosts
                else:
                    hosts_content += others

            removal_errors = validate_removed_pools(live_pools, pools, bindings)
            if removal_errors:
                raise ValueError(' '.join(removal_errors))
            if 'revision' not in data and len(pools) < len(live_pools):
                raise ValueError('Reload DHCP configuration before removing a pool.')
            binding_errors = validate_bindings_against_pools(bindings, pools)
            if binding_errors:
                raise ValueError(' '.join(binding_errors))
            validate_pool_protected_addresses(pools, hosts_content)

            validate_dhcp_config_candidate(
                conf, hosts_content, hosts_path, require_binary=True
            )

            # Preserve Docker symlink-backed persistent targets instead of
            # replacing the symlink itself.
            conf_target = os.path.realpath(conf_path) if os.path.islink(conf_path) else conf_path
            default_target = os.path.realpath(isc_default) if os.path.islink(isc_default) else isc_default
            hosts_target = os.path.realpath(hosts_path) if os.path.islink(hosts_path) else hosts_path
        except Exception as exc:
            result_json({
                'success': False,
                'error': f'DHCP configuration was not changed: {exc}',
                'validated': False,
                'rollback_performed': False,
            })

        rollback_performed = False
        was_running = dhcp_is_running()
        # Inventory Save also writes dhcpd.hosts.  One shared lock prevents either
        # transaction from rolling back over the other's newer reservations.
        journal = None
        try:
            service_state = 'running' if was_running else 'stopped'
            journal = begin_provision_transaction(
                'dhcp-config-save', [
                    (conf_target, conf, 0o664),
                    (default_target, isc_content, 0o664),
                    (hosts_target, hosts_content, 0o664),
                ], service_state, service_state,
            )
            mark_provision_transaction(journal, 'activating')
            atomic_write_text(conf_target, conf, 0o664)
            atomic_write_text(default_target, isc_content, 0o664)
            atomic_write_text(hosts_target, hosts_content, 0o664)
            with open(conf_target, 'r') as handle:
                if handle.read() != conf:
                    raise RuntimeError('DHCP config readback mismatch')
            with open(default_target, 'r') as handle:
                if handle.read() != isc_content:
                    raise RuntimeError('DHCP interface config readback mismatch')
            sync_provision_transaction_targets(journal)
            if was_running:
                ok, msg = restart_dhcp()
                if not ok:
                    raise RuntimeError(msg or 'DHCP failed to restart')
            else:
                ok, msg = True, 'configuration saved; service remains stopped'
            mark_provision_transaction(journal, 'committed')
            _clear_provision_transaction()
        except Exception as exc:
            detail = f'DHCP activation failed: {exc}'
            if journal and journal.get('phase') == 'committed':
                detail += '; data was committed but transaction cleanup is pending'
            elif journal:
                try:
                    problem = rollback_provision_transaction(journal)
                    rollback_performed = True
                    detail += '. ' + problem if problem else ''
                except Exception as restore_exc:
                    detail += '; rollback pending recovery: ' + str(restore_exc)
            result_json({
                'success': False,
                'error': detail,
                'dhcp_restart': False,
                'validated': True,
                'rollback_performed': rollback_performed,
            })

    # Persist related settings only after the DHCP transaction completed, and
    # never report a full success if that separate atomic write failed.
    related_updates = {}
    if discovery_range:
        related_updates['DISCOVERY_RANGE'] = discovery_range
    if 'auto_base_config' in data:
        related_updates['AUTO_BASE_CONFIG'] = 'true' if data['auto_base_config'] else 'false'
    if 'auto_ztp_disable' in data:
        related_updates['AUTO_ZTP_DISABLE'] = 'true' if data['auto_ztp_disable'] else 'false'
    if 'auto_set_hostname' in data:
        related_updates['AUTO_SET_HOSTNAME'] = 'true' if data['auto_set_hostname'] else 'false'
    try:
        update_nfa_conf_values(related_updates)
    except Exception as exc:
        result_json({
            'success': False,
            'error_code': 'write_failed',
            'error': (
                'DHCP configuration was saved, but related Provision settings '
                f'were not saved: {exc}'
            ),
            'dhcp_restart': bool(was_running),
            'validated': True,
            'rollback_performed': rollback_performed,
        })
    result_json({
        "success": True,
        "message": (f"{len(pools)} pool(s) saved. " + (f"Replaced in dhcpd.hosts: {', '.join(replaced)}. " if replaced else '')
                    + f"DHCP: {msg}"),
        "revision": dhcp_config_revision(conf, iface, isc_content),
        "automatic_discovery_range": default_discovery_range(conf),
        "dhcp_restart": bool(was_running),
        "validated": True,
        "rollback_performed": rollback_performed,
        "pools": len(pools),
        "server_ip": (str(pools[0]['server_ip'])
                      if pools[0]['server_ip'] is not None else ''),
    })


def action_save_dhcp_config():
    return run_with_dhcp_operation_lock(_action_save_dhcp_config_locked)

def parse_dhcp_leases(filepath):
    """Parse ISC dhcpd.leases file."""
    leases = []
    if not os.path.exists(filepath):
        return leases
    
    with open(filepath, 'r') as f:
        content = f.read()
    
    # Parse lease blocks
    lease_pattern = re.compile(
        r'lease\s+([\d.]+)\s*\{(.*?)\}',
        re.DOTALL
    )
    
    for m in lease_pattern.finditer(content):
        ip = m.group(1)
        block = m.group(2)
        
        lease = {'ip': ip, 'mac': '', 'hostname': '', 'start': '', 'end': '', 'state': 'active'}
        
        # Parse fields
        mac_m = re.search(r'hardware\s+ethernet\s+([\w:]+)', block)
        if mac_m:
            lease['mac'] = mac_m.group(1).lower()
        
        host_m = re.search(r'client-hostname\s+"([^"]*)"', block)
        if host_m:
            lease['hostname'] = host_m.group(1)
        
        start_m = re.search(r'starts\s+\d+\s+([\d/]+\s+[\d:]+)', block)
        if start_m:
            lease['start'] = start_m.group(1)
        
        end_m = re.search(r'ends\s+\d+\s+([\d/]+\s+[\d:]+)', block)
        if end_m:
            lease['end'] = end_m.group(1)
        
        state_m = re.search(r'binding\s+state\s+(\w+)', block)
        if state_m:
            lease['state'] = state_m.group(1)
        
        leases.append(lease)
    
    # Deduplicate: keep last lease per IP (most recent)
    seen = {}
    for l in leases:
        seen[l['ip']] = l
    
    return sorted(seen.values(), key=lambda x: x['ip'])

def count_free_addresses(pools):
    """Give each pool that has a range ``addresses`` and ``free``: how many a switch that nobody knows can still get.

    Taken is what has a lease that has not ended, what dhcpd has left alone because something answered there
    (abandoned), and what Inventory has reserved. When the leases cannot be read there is no number.
    """
    try:
        os.stat(os.path.dirname(DHCP_LEASES_FILE) + '/.')
        leases = parse_dhcp_leases(DHCP_LEASES_FILE)
        taken = {binding['ip'] for binding in parse_dhcp_hosts(get_dhcp_hosts_path(), strict=False)}
    except (OSError, ValueError):
        return
    now = time.strftime('%Y/%m/%d %H:%M:%S', time.gmtime())       # the lease file is in UTC
    taken.update(lease['ip'] for lease in leases
                 if lease['state'] == 'abandoned' or lease['state'] == 'active' and (not lease['end'] or lease['end'] > now))
    for pool in pools:
        try:
            first, last = (int(ipaddress.IPv4Address(pool[key])) for key in ('range_start', 'range_end'))
            inside = {int(ipaddress.IPv4Address(ip)) for ip in taken if ':' not in ip}
        except (KeyError, ValueError):
            continue
        pool['addresses'] = last - first + 1
        pool['free'] = pool['addresses'] - sum(first <= ip <= last for ip in inside)


def action_dhcp_leases():
    leases = parse_dhcp_leases(DHCP_LEASES_FILE)
    bindings = parse_dhcp_hosts(get_dhcp_hosts_path(), strict=False)
    result_json({
        "success": True,
        "leases": leases,
        "reserved_count": len(bindings)
    })


def action_dhcp_log():
    """Return the tail of the DHCP server log.
    Docker logs to DHCP_LOG_FILE (dhcpd -d). On systemd hosts we fall back to journalctl."""
    try:
        n = int(os.environ.get('LINES_PARAM') or 300)
    except Exception:
        n = 300
    n = max(20, min(n, 2000))
    text, source = '', ''
    # 1) Docker: tail the log file (read only the last chunk, efficient on big logs)
    if os.path.exists(DHCP_LOG_FILE):
        try:
            with open(DHCP_LOG_FILE, 'rb') as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 262144))
                chunk = f.read().decode('utf-8', 'replace')
            lines = chunk.splitlines()
            if lines:
                text = '\n'.join(lines[-n:])
                source = DHCP_LOG_FILE
        except Exception as e:
            text, source = 'Error reading %s: %s' % (DHCP_LOG_FILE, e), DHCP_LOG_FILE
    # 2) systemd host fallback: journalctl
    if not text:
        import shutil
        if shutil.which('journalctl'):
            for unit in ('isc-dhcp-server', 'dhcpd'):
                try:
                    r = subprocess.run(['sudo', 'journalctl', '-u', unit, '-n', str(n), '--no-pager'],
                                       capture_output=True, text=True, timeout=10)
                    if r.returncode == 0 and r.stdout.strip():
                        text, source = r.stdout, 'journalctl -u %s' % unit
                        break
                except Exception:
                    continue
    result_json({"success": True, "log": text, "source": source or DHCP_LOG_FILE,
                 "exists": bool(text)})

# ======================== LIST DEVICES ========================

def require_selected_identity(device):
    """Reject jobs from stale tabs that supplied only a logical name and IP."""
    for key, normalize in (('mac', normalize_identity_mac), ('serial', normalize_identity_serial)):
        if key in device:
            expected = device.setdefault('expected_' + key, device[key])
            if normalize(expected).casefold() != normalize(device[key]).casefold():
                raise ValueError(f'Conflicting {key} evidence at selection')
    if not (normalize_identity_mac(device.get('expected_mac')) or
            normalize_identity_serial(device.get('expected_serial'))):
        raise ValueError('Missing inventory MAC or serial at selection. Refresh and reselect the device.')


def selection_identities():
    """Snapshot the inventory the operator is selecting from, before any probe."""
    try:
        rows = load_canonical_inventory_bindings(include_monitored=True)
    except Exception as exc:
        error_json(f'Could not load current inventory: {exc}')
    return {(row['ip'], row['hostname'].removesuffix('.').lower()): {
        'expected_mac': normalize_identity_mac(row.get('mac', '')),
        'expected_serial': normalize_identity_serial(row.get('serial', '')),
    } for row in rows}


def action_list_devices():
    """List devices from devices.yaml for base config deploy target selection."""
    from parse_devices import load_provision_devices
    devices_file = os.path.join(NFA_DIR, 'devices.yaml')
    if not os.path.exists(devices_file):
        error_json(f"devices.yaml not found at {devices_file}")
    try:
        _, rows = load_provision_devices(devices_file)
    except (OSError, ValueError) as exc:
        error_json(str(exc))
    identities = selection_identities()
    groups = {}
    for ip, username, hostname, role in rows:
        role = role or 'ungrouped'
        dev = {'ip': ip, 'hostname': hostname, 'username': username, 'role': role}
        dev.update(identities.get((ip, str(hostname).removesuffix('.').lower()),
                                  {'expected_mac': '', 'expected_serial': ''}))
        groups.setdefault(role, []).append(dev)
    
    # Sort devices within each group by hostname
    for role in groups:
        groups[role].sort(key=lambda x: x['hostname'])
    
    # Flat list for backward compat
    all_devices = []
    for devs in groups.values():
        all_devices.extend(devs)
    all_devices.sort(key=lambda x: x['hostname'])
    
    result_json({"success": True, "devices": all_devices, "groups": groups})

# ======================== BASE CONFIG DEPLOY ========================

# File deployment mapping: source name -> (destination, permissions, extra_dest)
FILE_DEPLOY_MAP = {
    'bash.bashrc': [
        {'dest': '/etc/bash.bashrc', 'mode': '644'},
        {'dest': '/home/cumulus/.bashrc', 'mode': '644'}
    ],
    'motd.sh': [
        {'dest': '/etc/profile.d/motd.sh', 'mode': '755'}
    ],
    'tmux.conf': [
        {'dest': '/etc/tmux.conf', 'mode': '644'},
        {'dest': '/home/cumulus/.tmux.conf', 'mode': '644'}
    ],
    'nanorc': [
        {'dest': '/etc/nanorc', 'mode': '644'},
        {'dest': '/home/cumulus/.nanorc', 'mode': '644'}
    ],
    'cmd': [
        {'dest': '/usr/local/bin/cmd', 'mode': '755'}
    ],
    'nvc': [
        {'dest': '/usr/local/bin/nvc', 'mode': '755'}
    ],
    'nvt': [
        {'dest': '/usr/local/bin/nvt', 'mode': '755'}
    ],
    'exa': [
        {'dest': '/usr/bin/exa', 'mode': '755'}
    ]
}

BASE_STATE_FILE = '/etc/nfa-base-config.sha256'
ZTP_STATE_FILE = '/etc/nfa-ztp-disabled'
HOSTNAME_STATE_FILE = '/etc/nfa-hostname-target'
LEGACY_BASE_MARKER = '/etc/nfa-base-deployed'


def disable_ztp_shell():
    """Run under set -e. Publish the marker only after verifying live state.

    "ztp -s" prints what systemctl says about its service, in every release
    "state: disabled". The form of NVIDIA's guide, "State   disabled", was
    looked for, and no switch ever passed."""
    return (
        "sudo -n ztp -d; "
        "test \"$(systemctl is-enabled ztp.service 2>/dev/null)\" = disabled; "
        f"printf '%s\\n' disabled | sudo -n tee {ZTP_STATE_FILE} >/dev/null; "
        f"test \"$(sudo -n cat {ZTP_STATE_FILE})\" = disabled"
    )


def base_config_manifest(files, directory=None):
    digest = hashlib.sha256()
    selected = []
    for fname in sorted(set(files)):
        if fname not in FILE_DEPLOY_MAP:
            continue
        source = os.path.join(directory or BASE_CONFIG_DIR, fname)
        if not os.path.isfile(source):
            continue
        selected.append(fname)
        digest.update(fname.encode('utf-8') + b'\0')
        for target in FILE_DEPLOY_MAP[fname]:
            digest.update(target['dest'].encode('utf-8') + b'\0')
            digest.update(target['mode'].encode('ascii') + b'\0')
        with open(source, 'rb') as handle:
            if not os.fstat(handle.fileno()).st_size:
                raise ValueError(f'Empty Base Config file: {fname}')
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                digest.update(chunk)
    if not selected:
        raise ValueError('No source files found')
    return selected, digest.hexdigest()



def _deploy_to_device(device, files, disable_ztp):
    # Only the selected files go into this private, group-readable directory.
    # sudo -u NFA_USER scp inherits read access via the www-data group.
    try:
        with tempfile.TemporaryDirectory(dir=ensure_deploy_jobs_dir(), prefix='.base-') as stage:
            os.chmod(stage, 0o2750)
            for name in set(files):
                if name not in FILE_DEPLOY_MAP:
                    raise ValueError(f'Invalid base file: {name}')
                path = os.path.join(stage, name)
                shutil.copyfile(os.path.join(BASE_CONFIG_DIR, name), path)
                os.chmod(path, 0o640)
            selected, manifest = base_config_manifest(files, stage)
            if set(selected) != set(files) or manifest != device.get('base_manifest', manifest):
                raise ValueError('Selected base files changed. Refresh and retry.')
            return _send_base_snapshot(device, selected, disable_ztp, stage, manifest)
    except (OSError, ValueError) as exc:
        return {'ip': device['ip'], 'hostname': device['hostname'],
                'success': False, 'error': f'Cannot prepare base files: {exc}'}


def _send_base_snapshot(device, files, disable_ztp, stage, manifest):
    """Deploy base config files to a single device via SCP + SSH.
    Returns result dict.
    """
    ip = device['ip']
    hostname = device['hostname']
    username = device.get('username', 'cumulus')
    expected_mac = normalize_identity_mac(device.get('expected_mac', ''))
    expected_serial = normalize_identity_serial(device.get('expected_serial', ''))
    # Every configuration mutation is fail-closed. Callers must resolve a
    # current canonical inventory identity before reaching this function.
    identity_guard = remote_identity_guard_shell(expected_mac, expected_serial)

    result = {
        'ip': ip,
        'hostname': hostname,
        'success': False,
        'message': '',
        'error': '',
        'steps': {'connect': 'pending', 'scp': 'pending', 'files': 'pending',
                  'ztp_disable': 'pending' if disable_ztp else 'skipped',
                  'state_write': 'pending'}
    }

    remote_dir = f'/tmp/nfa-base-{uuid.uuid4().hex}'
    verify_commands = []
    # Check the whole transfer before installing the first file or writing
    # the completion marker. All basenames come from FILE_DEPLOY_MAP.
    for fname in files:
        with open(os.path.join(stage, fname), 'rb') as handle:
            checksum = hashlib.sha256(handle.read()).hexdigest()
        line = f'{checksum}  {remote_dir}/{fname}'
        verify_commands.append(f"printf '%s\\n' {shlex.quote(line)} | sha256sum -c -")
    ssh_opts = ['-o', 'ConnectTimeout=10', '-o', 'StrictHostKeyChecking=no', '-o', 'BatchMode=yes',
                '-o', 'LogLevel=ERROR', '-o', 'UserKnownHostsFile=/dev/null']

    def ssh_run(command, timeout=30, script_input=None):
        return subprocess.run(
            ['sudo', '-u', NFA_USER, 'ssh'] + ssh_opts +
            [f'{username}@{ip}', command],
            input=script_input, capture_output=True, text=True, timeout=timeout
        )

    def cleanup_remote_stage():
        try:
            ssh_run(f'rm -rf -- {shlex.quote(remote_dir)}', timeout=10)
        except Exception:
            pass

    # Step 1: Check connectivity and create a private staging directory.
    try:
        check_script = '\n'.join(filter(None, [
            'set -eu',
            identity_guard,
            f'mkdir -m 700 -- {shlex.quote(remote_dir)}',
            'echo ok',
        ])) + '\n'
        check = ssh_run('bash -s', timeout=15, script_input=check_script)
        if check.returncode != 0:
            detail = (check.stderr or check.stdout or '').strip()[-300:]
            if check.returncode == 42 or 'identity' in detail.lower():
                result['error'] = 'Identity verification failed: ' + detail
            else:
                result['error'] = 'SSH connection failed (key not configured?)'
            return result
        result['steps']['connect'] = 'success'
    except subprocess.TimeoutExpired:
        result['error'] = 'SSH connection timeout'
        return result
    except Exception as e:
        result['error'] = str(e)
        return result
    
    # Step 2: SCP the exact manifest to the private staging directory.
    scp_files = [os.path.join(stage, fname) for fname in files]
    try:
        # SCP separates the host and path with ':', so IPv6 (including a
        # collector-local scope) must be bracketed. SSH targets stay bare.
        scp_host = f'[{ip}]' if ':' in ip else ip
        scp_cmd = ['sudo', '-u', NFA_USER, 'scp'] + ssh_opts + scp_files + [f'{username}@{scp_host}:{remote_dir}/']
        scp_result = subprocess.run(scp_cmd, capture_output=True, text=True, timeout=60)
        if scp_result.returncode != 0:
            cleanup_remote_stage()
            result['error'] = f'SCP failed: {scp_result.stderr.strip()[:200]}'
            return result
        result['steps']['scp'] = 'success'
    except subprocess.TimeoutExpired:
        cleanup_remote_stage()
        result['error'] = 'SCP timeout'
        return result
    except Exception as e:
        cleanup_remote_stage()
        result['error'] = f'SCP error: {e}'
        return result
    
    # Step 3: Install and verify through a fail-fast remote script. Optional
    # actions cannot change the exit status of preceding file operations.
    install_commands = list(verify_commands)
    # The first time, what the site had there stays beside it: an automatic logout, a prompt, a banner.
    # As root: another account does not see the home of cumulus
    replaced = [target['dest'] for fname in files for target in FILE_DEPLOY_MAP[fname]]
    if 'bash.bashrc' in files:
        replaced += ['/home/cumulus/.bash_login', '/home/cumulus/.profile']
    install_commands.append(
        f'[ -e {LEGACY_BASE_MARKER} ] || sudo -n sh -c ' + shlex.quote(
            'for file; do [ ! -e "$file" ] || [ -e "$file.before-nfa" ] || cp -a -- "$file" "$file.before-nfa" || exit 1; done')
        + f' sh {shlex.join(replaced)}')
    # Invalidate any previous success before touching the first target.
    # A non-digest marker also overrides legacy success markers in Discover
    # and requires explicit repair rather than an automatic rollout.
    install_commands.extend([
        f"printf '%s\\n' installing | sudo -n tee {BASE_STATE_FILE} >/dev/null",
        f'test "$(sudo -n cat {BASE_STATE_FILE})" = installing',
    ])
    has_bashrc = False
    for fname in files:
        for target in FILE_DEPLOY_MAP[fname]:
            source = f'{remote_dir}/{fname}'
            install_commands.append(
                f"sudo -n install -m {target['mode']} -- {shlex.quote(source)} {shlex.quote(target['dest'])}"
            )
        if fname == 'bash.bashrc':
            has_bashrc = True

    if has_bashrc:
        # NFA may log in with another account than cumulus.
        install_commands.append('sudo -n rm -f /home/cumulus/.bash_login')
        install_commands.append("printf '%s\\n' '[ -f ~/.bashrc ] && . ~/.bashrc' | sudo -n tee /home/cumulus/.profile >/dev/null")

    install_commands.extend([
        f'sudo -n touch {LEGACY_BASE_MARKER}',
        f"printf '%s\\n' {shlex.quote(manifest)} | sudo -n tee {BASE_STATE_FILE} >/dev/null",
        f"test \"$(sudo -n cat {BASE_STATE_FILE})\" = {shlex.quote(manifest)}",
        "echo NFA_BASE_OK",
    ])
    if disable_ztp:
        install_commands.extend([
            disable_ztp_shell(),
            'echo NFA_ZTP_OK',
        ])

    remote_script = '\n'.join([
        'set -eu',
        identity_guard,
        f'STAGE={shlex.quote(remote_dir)}',
        "cleanup() { rm -rf -- \"$STAGE\"; }",
        'trap cleanup EXIT',
        'test -d "$STAGE"',
        *install_commands,
    ]) + '\n'
    try:
        ssh_result = ssh_run('bash -s', timeout=45, script_input=remote_script)
        base_ok = 'NFA_BASE_OK' in ssh_result.stdout
        ztp_ok = not disable_ztp or 'NFA_ZTP_OK' in ssh_result.stdout
        if base_ok:
            result['steps']['files'] = 'success'
            result['steps']['state_write'] = 'success'
        if disable_ztp and ztp_ok:
            result['steps']['ztp_disable'] = 'success'
        if ssh_result.returncode != 0 or not base_ok or not ztp_ok:
            detail = (ssh_result.stderr or ssh_result.stdout or 'remote command failed').strip()
            if ssh_result.returncode == 0:
                missing = []
                if not base_ok:
                    missing.append('base verification')
                if not ztp_ok:
                    missing.append('ZTP verification')
                detail = 'missing success marker: ' + ', '.join(missing)
            result['error'] = f'Remote install failed: {detail[-300:]}'
            return result
    except subprocess.TimeoutExpired:
        cleanup_remote_stage()
        result['error'] = 'SSH command timeout'
        return result
    except Exception as e:
        cleanup_remote_stage()
        result['error'] = f'SSH error: {e}'
        return result
    
    result['success'] = True
    result['manifest'] = manifest
    result['message'] = f'{len(files)} files deployed'
    return result


@contextmanager
def device_mutation_lock(ip):
    """Serialize all NFA configuration mutations for one target IP."""
    from addressing import normalize_address
    ip = normalize_address(str(ip or ''))
    os.makedirs(DISCOVERY_JOBS_DIR, exist_ok=True)
    device_key = hashlib.sha256(ip.encode('utf-8')).hexdigest()[:24]
    lock_path = os.path.join(
        DISCOVERY_JOBS_DIR, f'.device-deploy-{device_key}.lock'
    )
    with exclusive_file_lock(lock_path):
        yield


_fabric_operation_local = threading.local()


@contextmanager
def fabric_operation_lock(exclusive=False):
    """Exclude global device jobs while allowing per-device provision workers."""
    import grp
    held = getattr(_fabric_operation_local, 'mode', None)
    if held is not None:
        if exclusive and held != 'exclusive':
            raise RuntimeError('Cannot upgrade a shared device operation lock')
        yield
        return
    directory = os.environ.get('FABRIC_LOCK_DIR', os.path.join(WEB_ROOT, '.locks'))
    path = os.environ.get('FABRIC_LOCK_FILE', os.path.join(directory, 'fabric-api.lock'))
    os.makedirs(directory, mode=0o2770, exist_ok=True)
    try:
        os.chown(directory, -1, grp.getgrnam(os.environ.get('FABRIC_LOCK_GROUP', 'www-data')).gr_gid)
    except (KeyError, PermissionError):
        pass
    try:
        os.chmod(directory, 0o2770)
    except PermissionError:
        pass
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o660)
    with os.fdopen(fd, 'a+') as handle:
        try:
            os.fchmod(handle.fileno(), 0o660)
        except PermissionError:
            pass
        try:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            fcntl.flock(handle.fileno(), mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another config edit, deploy, diff or telemetry operation is running; retry when it finishes')
        try:
            _fabric_operation_local.mode = 'exclusive' if exclusive else 'shared'
            yield
        finally:
            del _fabric_operation_local.mode
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def canonical_device_mutation(device, *, upgrade_operation=None):
    """Pin current inventory assignment and serialize one device mutation."""
    with fabric_operation_lock(), inventory_shared_lock():
        bindings = _load_canonical_inventory_bindings_unlocked(include_monitored=True)
        canonical = canonicalize_inventory_target(device, bindings)
        if device.get('automatic_provision') and any(
            b['ip'] == canonical['ip'] and b.get('commented') for b in bindings
        ):
            raise ValueError('Inventory entry disabled before automatic provisioning')
        with device_mutation_lock(canonical['ip']):
            # The worker's fabric lock disappears on a crash, but an
            # installer can remain active on the switch. Only the matching
            # internal operation may finish that switch's own upgrade.
            for job in list_upgrade_jobs(strict=True):
                for target in job['devices'] if upgrade_job_is_open(job) else uncertain_upgrade_devices(job):
                    if upgrade_operation and target.get('operation_id') == upgrade_operation:
                        continue
                    if same_upgrade_target(target, canonical):
                        raise RuntimeError('Upgrade still reserves this device. Check it in Provision > Upgrade '
                                           'before deploying.')
            yield canonical


def deploy_to_device(device, files, disable_ztp, *, upgrade_operation=None):
    """Authorize and serialize irreversible base-config writes per switch."""
    try:
        with canonical_device_mutation(device, upgrade_operation=upgrade_operation) as canonical:
            if 'deploy_order' in device:
                claim_deploy_order(canonical['ip'], 'base', device['deploy_order'])
            if 'base_manifest' in device:
                canonical['base_manifest'] = device['base_manifest']
            return _deploy_to_device(canonical, files, disable_ztp)
    except Exception as exc:
        return {
            'ip': str(device.get('ip', '')),
            'hostname': str(device.get('hostname', '')),
            'success': False,
            'error': f'Target authorization failed: {exc}',
        }

def prepare_base_config_deploy(data, *, queued=False):
    """Validate base-config deploy request and resolve per-device SSH usernames."""
    from addressing import normalize_address
    if not isinstance(data, dict):
        raise ValueError("Invalid JSON data")
    files = data.get('files', [])
    devices = data.get('devices', [])
    disable_ztp = data.get('disable_ztp', False)
    if not isinstance(disable_ztp, bool):
        raise ValueError('disable_ztp must be true or false')

    if not isinstance(files, list) or any(not isinstance(f, str) or f not in FILE_DEPLOY_MAP for f in files):
        raise ValueError('Invalid base file selection')
    if not isinstance(devices, list) or not devices:
        raise ValueError("No devices selected")
    if len(devices) > 1000:
        raise ValueError('Too many devices selected')

    try:
        inventory = load_canonical_inventory_bindings(include_monitored=True)
    except Exception as exc:
        raise ValueError(f'Could not load current inventory: {exc}') from exc
    ssh_users = _devices_yaml_ssh_users()
    requested_devices = []
    seen_ips = set()
    for device in devices:
        if not isinstance(device, dict):
            raise ValueError('Invalid device target')
        hostname = str(device.get('hostname', '')).strip()
        raw_ip = str(device.get('ip', '')).strip()
        raw_username = str(device.get('username', '') or '').strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', hostname):
            raise ValueError('Invalid device hostname')
        try:
            ip = normalize_address(raw_ip)
        except ValueError:
            raise ValueError(f'Invalid device IP: {raw_ip}')
        if ip in seen_ips:
            raise ValueError(f'Duplicate deploy target: {ip}')
        seen_ips.add(ip)
        if raw_username:
            username = _valid_ssh_username(raw_username)
        else:
            username = resolve_device_ssh_username(
                hostname=hostname, ip=ip, user_map=ssh_users
            )
        # Pin the operator's targets before queuing. The worker revalidates
        # these values under the inventory lock before any switch I/O.
        if queued or 'mac' in device or 'serial' in device:
            require_selected_identity(device)
        requested_devices.append(canonicalize_inventory_target({
            'hostname': hostname, 'ip': ip, 'username': username,
            **{key: device[key] for key in ('expected_mac', 'expected_serial') if key in device},
        }, inventory))

    order = next_deploy_order()
    files = files or list(FILE_DEPLOY_MAP)
    try:
        available_files, manifest = base_config_manifest(files)
    except OSError as exc:
        raise ValueError(f'Cannot read selected base files: {exc}') from exc
    if set(files) != set(available_files):
        raise ValueError('Missing selected base files: ' + ', '.join(sorted(set(files) - set(available_files))))
    for device in requested_devices:
        device['base_manifest'] = manifest
        device['deploy_order'] = order
    return requested_devices, available_files, disable_ztp


def action_deploy_base_config():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    try:
        requested_devices, files, disable_ztp = prepare_base_config_deploy(data)
    except ValueError as exc:
        error_json(str(exc))

    # Deploy in parallel (20 workers max)
    results = []
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {
            executor.submit(deploy_to_device, dev, files, disable_ztp): dev
            for dev in requested_devices
        }
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as e:
                dev = futures[future]
                results.append({
                    'ip': dev['ip'],
                    'hostname': dev['hostname'],
                    'success': False,
                    'error': str(e)
                })
    
    # Sort by hostname
    results.sort(key=lambda x: x['hostname'])
    
    ok = sum(1 for r in results if r['success'])
    fail = len(results) - ok
    
    result_json({
        "success": True,
        "results": results,
        "summary": {"ok": ok, "fail": fail, "total": len(results)}
    })

# ======================== OS UPGRADE ========================

def image_version_from_name(name):
    m = re.search(r'cumulus-linux-([0-9][A-Za-z0-9._-]*?)-', name)
    return m.group(1) if m else ''


def valid_os_image_name(name):
    return isinstance(name, str) and bool(re.fullmatch(r'[A-Za-z0-9_.-]+\.(?:bin|img|iso)', name))


def resolve_os_image_path(name):
    """Prefer persistent storage while retaining native legacy compatibility."""
    if not valid_os_image_name(name):
        return None
    persistent = os.path.join(PROVISION_UPLOAD_DIR, name)
    if os.path.isfile(persistent):
        return persistent
    legacy = os.path.join(WEB_ROOT, name)
    if os.path.isfile(legacy):
        return legacy
    return None


def publish_provision_root_link(name):
    """Expose a persistent upload at the historical web-root URL."""
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name or ''):
        return False
    stored = os.path.join(PROVISION_UPLOAD_DIR, name)
    if not os.path.lexists(stored):
        return False
    link = os.path.join(WEB_ROOT, name)
    relative_target = os.path.relpath(stored, WEB_ROOT)
    try:
        if os.path.lexists(link):
            os.remove(link)
        os.symlink(relative_target, link)
        return True
    except Exception:
        command = 'ln -sfn -- %s %s' % (
            shlex.quote(relative_target), shlex.quote(link)
        )
        result = subprocess.run(
            ['sudo', '-u', NFA_USER, 'bash', '-c', command],
            capture_output=True, timeout=10,
        )
        # The upload transaction trusts this verdict, so confirm the link the
        # helper was supposed to leave behind instead of only its exit status.
        return result.returncode == 0 and os.path.islink(link) and \
            os.readlink(link) == relative_target


def provision_root_link_state(name):
    """Report whether a stored image is reachable at its web-root URL.

    'ok' when nginx already serves the name, either through the published
    compatibility symlink or as the regular file a pre-persistence layout
    kept there; 'missing' when nothing occupies the path; 'foreign' when
    something else does.
    """
    if not re.fullmatch(r'[A-Za-z0-9_.-]+', name or ''):
        return 'foreign'
    link = os.path.join(WEB_ROOT, name)
    if os.path.islink(link):
        expected = os.path.relpath(
            os.path.join(PROVISION_UPLOAD_DIR, name), WEB_ROOT
        )
        return 'ok' if os.readlink(link) == expected else 'foreign'
    if os.path.isfile(link):
        # Never replace an operator's regular file. A second copy must be
        # byte-identical to the persistent image we advertise to the UI.
        persistent = os.path.join(PROVISION_UPLOAD_DIR, name)
        try:
            os.stat(persistent)
        except FileNotFoundError:
            return 'ok'
        except OSError:
            return 'foreign'
        try:
            if os.path.samefile(link, persistent):
                return 'ok'
            if os.path.getsize(link) != os.path.getsize(persistent):
                return 'foreign'
            with open(link, 'rb') as served, open(persistent, 'rb') as stored:
                while True:
                    data = served.read(1024 * 1024)
                    if data != stored.read(1024 * 1024):
                        return 'foreign'
                    if not data:
                        return 'ok'
        except OSError:
            return 'foreign'
    return 'missing' if not os.path.lexists(link) else 'foreign'


def ensure_provision_root_link(name):
    """Restore a stored image's web-root URL when it went missing.

    An upload publishes the link inside its own atomic transaction and the
    Docker entrypoint rebuilds every one of them at container start, but a
    native install had nothing that reconciled them afterwards: an image
    copied in by hand, or one whose link was lost, stays listed and bindable
    while http://server/<image> answers 404 -- which only surfaces once
    onie-install runs on the switch.  A regular file at that path is never
    replaced; the legacy layout serves the image from there.
    """
    state = provision_root_link_state(name)
    if state == 'ok':
        return True
    link = os.path.join(WEB_ROOT, name)
    if state == 'foreign' and os.path.lexists(link) and not os.path.islink(link):
        return False
    return publish_provision_root_link(name)


def reconcile_provision_root_links(images):
    """Re-publish every listed image that is stored but no longer served."""
    healed = False
    upload_dir = os.path.abspath(PROVISION_UPLOAD_DIR)
    for image in images:
        if image.get('served') or \
                os.path.dirname(os.path.abspath(image.get('path', ''))) != upload_dir:
            continue
        try:
            healed = ensure_provision_root_link(image['name']) or healed
        except Exception:
            pass
    return healed


def publish_uploaded_image(stage, destination, filename, expected_size):
    """Atomically publish an upload and restore the old image on any failure."""
    if expected_size <= 0 or os.path.getsize(stage) != expected_size:
        raise ValueError('Uploaded image is empty or incomplete')
    rollback_path = None
    legacy_rollback_path = None
    legacy_path = os.path.join(WEB_ROOT, filename)

    def hardlink_snapshot(source, snapshot):
        try:
            os.link(source, snapshot)
            return
        except PermissionError:
            command = 'ln -- %s %s' % (
                shlex.quote(source), shlex.quote(snapshot)
            )
            result = subprocess.run(
                ['sudo', '-u', NFA_USER, 'bash', '-c', command],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                raise OSError(
                    result.stderr.strip() or 'Could not snapshot legacy image'
                )

    def restore_legacy_snapshot(snapshot, target):
        try:
            if os.path.lexists(target):
                os.unlink(target)
            os.replace(snapshot, target)
            return
        except PermissionError:
            command = 'mv -f -- %s %s' % (
                shlex.quote(snapshot), shlex.quote(target)
            )
            result = subprocess.run(
                ['sudo', '-u', NFA_USER, 'bash', '-c', command],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                raise OSError(
                    result.stderr.strip() or 'Could not restore legacy image'
                )

    with upgrade_coordinator_lock():
        used = image_in_use_error(filename)
        if used:
            raise RuntimeError(used + ' The image cannot be replaced.')

        if provision_root_link_state(filename) == 'foreign':
            raise RuntimeError(
                'The web-root file conflicts with this upload. Resolve the conflict before replacing it.'
            )
        if os.path.lexists(destination):
            if not os.path.isfile(destination):
                raise RuntimeError('Upload destination is not a regular file')
            rollback_path = os.path.join(
                os.path.dirname(destination),
                f'.{filename}.rollback-{os.getpid()}-{uuid.uuid4().hex}',
            )
            # Same-filesystem hard link: O(1) even for multi-gigabyte images.
            os.link(destination, rollback_path)

        # A pre-persistence native install may still keep the only old image
        # as a regular WEB_ROOT file. publish_provision_root_link replaces that
        # path, so snapshot it independently before touching either location.
        if os.path.abspath(legacy_path) != os.path.abspath(destination) and \
           os.path.isfile(legacy_path) and not os.path.islink(legacy_path):
            legacy_rollback_path = os.path.join(
                WEB_ROOT,
                f'.{filename}.rollback-{os.getpid()}-{uuid.uuid4().hex}',
            )
            hardlink_snapshot(legacy_path, legacy_rollback_path)

        committed = False
        try:
            os.replace(stage, destination)
            try:
                os.chmod(destination, 0o664)
            except PermissionError:
                # The sudo fallback publishes an nfa-owned stage that
                # www-data cannot chmod; the privileged step already set 0664.
                if stat.S_IMODE(os.stat(destination).st_mode) != 0o664:
                    raise
            actual_size = os.path.getsize(destination)
            if actual_size != expected_size:
                raise RuntimeError(
                    f'Published image size mismatch ({actual_size}/{expected_size} bytes)'
                )
            fsync_directory(os.path.dirname(destination))
            if not publish_provision_root_link(filename):
                raise RuntimeError(
                    'web-root compatibility link could not be published'
                )
            committed = True
            return actual_size
        except Exception:
            try:
                if rollback_path:
                    try:
                        os.replace(rollback_path, destination)
                    except OSError:
                        # Do not keep serving the unconfirmed image if the
                        # rename failed. Keep the snapshot through recovery.
                        os.unlink(destination)
                        os.link(rollback_path, destination)
                    if not legacy_rollback_path and not ensure_provision_root_link(filename):
                        raise RuntimeError('Restored image URL is unavailable')
                else:
                    try:
                        os.unlink(destination)
                    except FileNotFoundError:
                        pass
                if legacy_rollback_path:
                    restore_legacy_snapshot(legacy_rollback_path, legacy_path)
                fsync_directory(os.path.dirname(destination))
                committed = True
            except Exception as exc:
                copies = ', '.join(p for p in (rollback_path, legacy_rollback_path) if p)
                raise RuntimeError(f'Image rollback incomplete: {exc}. Check {destination}'
                                   + (f' and recovery paths {copies}' if copies else '')) from exc
            raise
        finally:
            if committed and rollback_path:
                remove_upload_temp(rollback_path)
            if committed and legacy_rollback_path and os.path.lexists(legacy_rollback_path):
                try:
                    os.unlink(legacy_rollback_path)
                except OSError:
                    subprocess.run(
                        ['sudo', '-u', NFA_USER, 'rm', '-f', legacy_rollback_path],
                        capture_output=True, timeout=10,
                    )


def list_os_image_objects():
    images = []
    seen = set()
    import glob as g
    for image_root in (PROVISION_UPLOAD_DIR, WEB_ROOT):
        for ext in ['*.bin', '*.img', '*.iso']:
            for f in g.glob(os.path.join(image_root, ext)):
                name = os.path.basename(f)
                # Root-level compatibility links point back into persistent
                # storage; list each image once from its canonical location.
                if name.startswith('onie-installer') or name in seen or not os.path.isfile(f):
                    continue
                seen.add(name)
                size_bytes = os.path.getsize(f)
                images.append({
                    'name': name,
                    'size': f'{size_bytes / 1048576:.0f} MB' if size_bytes > 1048576 else f'{size_bytes / 1024:.0f} KB',
                    'size_bytes': size_bytes,
                    'version': image_version_from_name(name),
                    'path': f,
                    # Stored is not served: ZTP and ONIE fetch the image over
                    # HTTP, so report the web-root URL separately.
                    'served': provision_root_link_state(name) == 'ok',
                })
    images.sort(key=lambda x: x['name'])
    return images

# What clagd says of a switch with an MLAG peer: who the two are, whether it sees the peer, which bonds both of them have
# up, and which are up on this switch alone. After its start clagd holds the bonds of a switch down for three minutes.
# "MLAG=null" is a clagd that gave no answer.
MLAG_PROBE = (
    "if grep -qsE '^[[:space:]]*clagd-peer-ip' /etc/network/interfaces /etc/network/interfaces.d/*; then timeout 5 clagctl -j 2>/dev/null | python3 -c '"
    'import json, sys; said = json.load(sys.stdin); state = said["status"]; '
    'bonds = {name: bond for name, bond in said.get("clagIntfs", {}).items() if bond.get("clagId")}; '
    'print("MLAG=" + json.dumps({"id": state["ourId"], "peer": state["peerId"], "alive": state["peerAlive"] is True, "pair": state.get("sysMac"), "role": state.get("ourRole"), '
    '"both": sorted(name for name in bonds if bonds[name].get("status") == "dual"), '
    '"alone": sorted(name for name in bonds if bonds[name].get("status") == "single" and bonds[name].get("operstate") == "up")}))'
    "' 2>/dev/null || echo MLAG=null; fi"
)

# The same for EVPN multihoming: the Ethernet Segments of the switch with their bonds, and the VTEPs of the other switches that
# have them up. FRR holds these bonds down for three minutes after its start. "SEGMENTS=null" is an FRR that gave no answer.
SEGMENTS_PROBE = (
    "if sudo -n grep -qsE '^[[:space:]]*evpn mh es-(id|sys-mac)' /etc/frr/frr.conf; then sudo -n timeout 5 vtysh -c 'show evpn es json' 2>/dev/null | python3 -c '"
    'import json, os, sys; state = lambda port: "/sys/class/net/%s/operstate" % port; '
    'print("SEGMENTS=" + json.dumps({one["esi"]: {"port": one["accessPort"], "vteps": [other["vtep"] for other in one.get("vteps", [])], '
    '"up": os.path.exists(state(one["accessPort"])) and open(state(one["accessPort"])).read().strip() == "up"} '
    'for one in json.load(sys.stdin) if one.get("accessPort") and "local" in one.get("flags", one.get("type", []))}))'
    "' 2>/dev/null || echo SEGMENTS=null; fi"
)


def mlag_pairs(infos):
    """{ip: the ip of its MLAG peer} for the pairs of which both switches are among these, by what their clagd says."""
    said = {info['ip']: info['mlag'] for info in infos if info.get('mlag')}
    by_id, by_mac = {one['id']: ip for ip, one in said.items()}, {}
    for ip, one in said.items():
        by_mac.setdefault(one.get('pair'), []).append(ip)
    pairs = {}
    for ip, one in said.items():
        # Without its peerlink clagd knows no peer, 00:00:00:00:00:00, and the system MAC is that of both still
        others = [other for other in by_mac[one.get('pair')] if other != ip and one.get('pair') and not one['alive']]
        peer = by_id.get(one['peer'], others[0] if len(others) == 1 else None)
        if peer and peer != ip:
            pairs[ip], pairs[peer] = peer, ip
    return pairs


def goes_first(one, other):
    """Of an MLAG pair the secondary switch: the roles change once then, and not twice."""
    return (one.get('role'), other.get('role')) == ('secondary', 'primary')


def and_more(names):
    names = list(names)
    return ', '.join(names[:3]) + ' and more' * (len(names) > 3)


def segment_peers(infos):
    """{ip: {ip of another switch: {ESI: the VTEP of that one}}} for those among these that have an Ethernet Segment in common.

    A switch names the VTEPs of all others, and not its own: what it names and the other one does not is the other one.
    """
    said = {info['ip']: info['segments'] for info in infos if info.get('segments')}
    peers = {}
    for ip, mine in said.items():
        for other, theirs in said.items():
            shared = sorted(set(mine) & set(theirs)) if other != ip else ()
            if shared:
                peers.setdefault(ip, {})[other] = {esi: sorted(set(mine[esi]['vteps']) - set(theirs[esi]['vteps'])) for esi in shared}
    return peers


def get_device_version(device):
    from parse_devices import SSH_USERNAME_RE
    ip = device.get('ip', '')
    hostname = device.get('hostname', ip)
    username = device.get('username', 'cumulus')
    result = {
        'ip': ip,
        'hostname': hostname,
        'username': username,
        'role': device.get('role', ''),
        'reachable': False,
        'current_version': '',
        'startup_config': False,
        'base_deployed': False,
        'upgrade_exit': None,
        'upgrade_operation': '',
        'upgrade_log': '',
        'error': '',
    }
    if not SSH_USERNAME_RE.fullmatch(str(username or '')):
        result['error'] = 'Invalid SSH username'
        return result
    try:
        cmd = (
            "echo OK; "
            "version=$(sed -n 's/^VERSION_ID=//p' /etc/os-release 2>/dev/null | tr -d '\"'); "
            "test -n \"$version\" || version=$(sed -n 's/^DISTRIB_RELEASE=//p' /etc/lsb-release 2>/dev/null | tr -d '\"'); "
            "printf 'NFA_VERSION=%s\\n' \"$version\"; "
            "test -s /etc/nvue.d/startup.yaml && echo STARTUP_OK || echo STARTUP_MISSING; "
            "test -f /etc/nfa-base-deployed && echo BASE_DEPLOYED || echo BASE_PENDING; "
            "test -s /tmp/nfa-upgrade.operation && printf 'UPGRADE_OPERATION=%s\\n' \"$(cat /tmp/nfa-upgrade.operation)\" || true; "
            "test -s /tmp/nfa-upgrade.exit && printf 'UPGRADE_EXIT=%s\\n' \"$(cat /tmp/nfa-upgrade.exit)\" || true; "
            "test -s /tmp/nfa-upgrade.log && printf 'UPGRADE_LOG=%s\\n' \"$(tail -1 /tmp/nfa-upgrade.log | tr '\\r\\n' '  ')\" || true; "
            + MLAG_PROBE + '; ' + SEGMENTS_PROBE
        )
        # A reboot may return a different machine on the same address.
        # Run the identity check and OS probe in one SSH session.
        verify_identity = device.get('operation_id') or device.get('expected_mac') or device.get('expected_serial')
        if verify_identity:
            cmd = remote_identity_guard_shell(
                device.get('expected_mac'), device.get('expected_serial')
            ) + '\n' + cmd
        r = subprocess.run(
            ['sudo', '-u', NFA_USER, 'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
             '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
             '-o', 'LogLevel=ERROR', f'{username}@{ip}', cmd],
            capture_output=True, text=True, timeout=12
        )
        if r.returncode == 42 and verify_identity:
            result['identity_error'] = (r.stderr or 'Device identity changed').strip()[:300]
            return result
        if r.returncode != 0 or 'OK' not in r.stdout:
            result['error'] = (r.stderr or 'SSH failed').strip()[:200]
            return result
        lines = [x.strip() for x in r.stdout.splitlines() if x.strip()]
        result['reachable'] = True
        for line in lines:
            if line.startswith('UPGRADE_EXIT='):
                try:
                    result['upgrade_exit'] = int(line.split('=', 1)[1])
                except ValueError:
                    pass
                continue
            if line.startswith('UPGRADE_OPERATION='):
                result['upgrade_operation'] = line.split('=', 1)[1][:100]
                continue
            if line.startswith('UPGRADE_LOG='):
                result['upgrade_log'] = line.split('=', 1)[1][:300]
                continue
            if line.startswith('MLAG='):
                result['mlag'] = json.loads(line.split('=', 1)[1])
                continue
            if line.startswith('SEGMENTS='):
                result['segments'] = json.loads(line.split('=', 1)[1])
                continue
            version = re.fullmatch(r'NFA_VERSION=([0-9][A-Za-z0-9._-]{0,99})', line)
            if version:
                result['current_version'] = version.group(1)
        result['startup_config'] = 'STARTUP_OK' in lines
        result['base_deployed'] = 'BASE_DEPLOYED' in lines
        return result
    except Exception as e:
        result['error'] = str(e)[:200]
        return result

def action_upgrade_candidates():
    from parse_devices import load_provision_devices
    devices_file = os.path.join(NFA_DIR, 'devices.yaml')
    if not os.path.exists(devices_file):
        error_json(f"devices.yaml not found at {devices_file}")
    try:
        _, rows = load_provision_devices(devices_file)
    except (OSError, ValueError) as exc:
        error_json(str(exc))
    identities = selection_identities()
    devices = [{'ip': ip, 'hostname': hostname, 'username': username, 'role': role or 'ungrouped'}
               for ip, username, hostname, role in rows]

    candidates = []
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {executor.submit(get_device_version, d): d for d in devices}
        for future in as_completed(futures):
            info = future.result()
            target = futures[future]
            info.update(identities.get((target['ip'], str(target['hostname']).removesuffix('.').lower()),
                                       {'expected_mac': '', 'expected_serial': ''}))
            candidates.append(info)
            # Stream one NDJSON progress line per device as it completes so
            # the fastcgi timeout never cuts off a full-fabric sweep.
            if info.get('reachable'):
                status = 'ok'
            elif info.get('error') == 'Invalid SSH username':
                status = 'error'
            else:
                status = 'unreachable'
            sys.stdout.write(json.dumps({
                'device': info.get('hostname', ''),
                'version': info.get('current_version') or None,
                'status': status,
            }) + '\n')
            sys.stdout.flush()
    candidates.sort(key=lambda x: x.get('hostname', ''))
    result_json({'success': True, 'devices': candidates, 'images': list_os_image_objects(),
                 'server_ip': get_server_ip([device['ip'] for device in devices]), 'done': True})

def check_upgrade_image_download(device, image_url):
    """Read-only, bounded HTTP check from the switch that will fetch the image."""
    script = '\n'.join([
        'set -eu',
        f'IMAGE_URL={shlex.quote(image_url)}',
        'curl --globoff --fail --silent --show-error --connect-timeout 5 '
        '--max-time 15 --head -- "$IMAGE_URL" >/dev/null',
        'echo NFA_HTTP_OK',
    ]) + '\n'
    try:
        result = subprocess.run(
            ['sudo', '-u', NFA_USER, 'ssh', '-o', 'BatchMode=yes',
             '-o', 'ConnectTimeout=8', '-o', 'StrictHostKeyChecking=no',
             '-o', 'UserKnownHostsFile=/dev/null', '-o', 'LogLevel=ERROR',
             f"{device.get('username', 'cumulus')}@{device['ip']}", 'bash -s'],
            input=script, capture_output=True, text=True, timeout=25,
        )
        if result.returncode == 0 and 'NFA_HTTP_OK' in result.stdout:
            return ''
        return (result.stderr or result.stdout or 'HTTP check failed').strip()[-300:]
    except Exception as exc:
        return str(exc)[:300]


def check_upgrade_management_recovery(device, operation_id='', image_url='', ztp_url=''):
    """Read saved IPv6 recovery evidence, or save it during guarded launch.

    Literal IPv4 retains its existing flow. DNS/SSH aliases are checked using
    SSH_CONNECTION, so a hostname resolving to IPv6 cannot bypass validation.
    No switch-side YAML dependency is required.
    """
    from addressing import address_family
    from upgrade_management import probe_shell, validate_snapshot
    if address_family(device.get('ip', '')) == 4:
        return {'expected': None, 'evidence': 'IPv4 management transport'}
    script = 'set -eu\n'
    if operation_id:
        script += remote_identity_guard_shell(
            device.get('expected_mac', ''), device.get('expected_serial', '')
        ) + '\n'
        script += '\n'.join([
            'OPERATION_ID=' + shlex.quote(operation_id),
            'current_operation="$(sudo cat /tmp/nfa-upgrade.operation 2>/dev/null || true)"',
            'if [ "$current_operation" = "$OPERATION_ID" ]; then',
            "  if pgrep -f '/usr/cumulus/bin/onie-install' >/dev/null 2>&1 || [ -s /tmp/nfa-upgrade.exit ]; then",
            '    echo NFA_UPGRADE_ALREADY_STARTED; exit 0',
            '  fi',
            "elif pgrep -f '/usr/cumulus/bin/onie-install' >/dev/null 2>&1; then",
            '  echo "another NFA upgrade operation is already running" >&2; exit 75',
            'fi',
            'for resource in ' + shlex.quote(image_url) + ' ' + shlex.quote(ztp_url) + '; do',
            '  curl --globoff --fail --silent --show-error --connect-timeout 5 --max-time 10 --head -- "$resource" >/dev/null',
            'done',
            # Save only IPv6 here. A DNS target using IPv4 keeps the historical
            # config-save step in the dispatch shell below.
            'set -- ${SSH_CONNECTION:-}',
            'case "${3:-}" in *:*) sudo nv config save ;; esac',
        ]) + '\n'
    script += probe_shell()
    try:
        result = subprocess.run(
            ['sudo', '-u', NFA_USER, 'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
             '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
             '-o', 'LogLevel=ERROR', f"{device.get('username', 'cumulus')}@{device['ip']}", 'bash -s'],
            input=script, capture_output=True, text=True, timeout=55 if operation_id else 30,
        )
        if result.returncode != 0:
            raise ValueError((result.stderr or 'Could not read saved management configuration').strip()[-300:])
        if operation_id and 'NFA_UPGRADE_ALREADY_STARTED' in result.stdout.splitlines():
            return {'already_started': True}
        prefix = 'NFA_MGMT_SNAPSHOT='
        lines = [line[len(prefix):] for line in result.stdout.splitlines() if line.startswith(prefix)]
        if len(lines) != 1:
            raise ValueError('Management recovery probe did not return a complete snapshot')
        expected, evidence = validate_snapshot(json.loads(lines[0]), device['ip'])
        return {'expected': expected, 'evidence': evidence}
    except Exception as exc:
        return {'error': 'Management recovery not verified: ' + str(exc)[:350]}


CONFIGURED_BY_FILES = ('Configured by files: {files}. The installer takes only the configuration of NVUE along, '
                       'and the switch would come back without its own')


def check_upgrade_files_by_hand(device):
    """(why not, what stands beside the configuration of NVUE and is not taken along)"""
    from files_by_hand import command
    try:
        result = subprocess.run(
            ['sudo', '-u', NFA_USER, 'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
             '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
             '-o', 'LogLevel=ERROR', f"{device.get('username', 'cumulus')}@{device['ip']}", 'bash -s'],
            input=command('install'), capture_output=True, text=True, timeout=25,
        )
        # A switch can say more, in the .bashrc of the account
        answer = dict(re.findall(r'^(BY_HAND|BESIDE)=(.*)$', result.stdout, re.M))
        if result.returncode != 0 or len(answer) != 2:
            raise ValueError((result.stderr or 'no answer').strip()[-200:])
    except Exception as exc:
        return f'Could not read how this switch is configured: {str(exc)[:250]}', ''
    kept, beside = answer['BY_HAND'], answer['BESIDE']
    return CONFIGURED_BY_FILES.replace('{files}', kept) if kept else '', beside


def run_upgrade_precheck(device, target_version, image_name, server_ip):
    info = get_device_version(device)
    for key in ('expected_mac', 'expected_serial'):
        info[key] = device.get(key, '')
    info['target_version'] = target_version
    info['precheck_ok'] = False
    checks = []
    if info.get('identity_error'):
        checks.append(info['identity_error'])
    elif not info['reachable']:
        checks.append('SSH failed')
    if not info.get('current_version'):
        checks.append('Current version unknown')
    if info.get('current_version') == target_version:
        checks.append('Already at target')
    release = [int(part) for part in re.findall(r'\d+', info.get('current_version') or '')[:2]]
    if release and release < [5, 8]:
        # Its onie-install knows no -t and refuses the whole command, after
        # the image has been sent. Without -t the settings would be lost.
        checks.append('onie-install before Cumulus Linux 5.8 cannot take the saved configuration along')
    elif release and [int(part) for part in re.findall(r'\d+', target_version)[:2]] < release:
        # NVUE refuses a file as a whole for one name that it does not know: the auto-save of 5.10
        # and the addresses of 5.15 are in the configuration that these releases are shipped with.
        checks.append(f"{target_version} is older than {info['current_version']}: its NVUE refuses a configuration with names that it "
                      'does not know, and the switch would come back without its own')
    if not info.get('startup_config'):
        checks.append('startup.yaml missing')
    if not resolve_os_image_path(image_name):
        checks.append('Image missing on server')
    if not is_valid_server_ref(server_ip):
        checks.append('Invalid image server')
    if not checks:
        from addressing import http_url
        download_error = check_upgrade_image_download(device, http_url(server_ip, image_name))
        if download_error:
            checks.append('Image download is not reachable from device: ' + download_error)
    beside = ''
    if not checks:
        by_hand, beside = check_upgrade_files_by_hand(device)
        if by_hand:
            checks.append(by_hand)
    if not checks:
        recovery = check_upgrade_management_recovery(device)
        if recovery.get('error'):
            checks.append(recovery['error'])
        else:
            info['management_recovery'] = recovery['evidence']
    if not checks:
        # Precheck is deliberately read-only. The guarded launch path repeats
        # HTTP checks and validates the freshly saved IPv6 config again before
        # invoking onie-install. This is evidence, not a real reboot test.
        info['precheck_ok'] = True
        evidence = info.get('management_recovery', '')
        checks.append('OK: ' + evidence if evidence.startswith('Static IPv6 ') else 'OK')
        if beside:
            checks.append(f'Not taken along, for NVUE does not know it: {beside}')
    info['checks'] = checks
    return info

def upgrade_base_manifest():
    selected, digest = base_config_manifest(FILE_DEPLOY_MAP)
    missing = set(FILE_DEPLOY_MAP).difference(selected)
    if missing:
        raise ValueError('Missing Base Config files: ' + ', '.join(sorted(missing)))
    return digest


def upgrade_inputs(image_name, target_version, server_ip, base_after):
    """Fingerprint exactly what Precheck approved, once for the whole batch."""
    path = resolve_os_image_path(image_name)
    if not path or not os.path.getsize(path):
        raise ValueError('Selected image is missing or empty')
    version = image_version_from_name(image_name)
    if version and version != target_version:
        raise ValueError('Target version does not match selected image version')
    if provision_root_link_state(image_name) == 'foreign':
        raise ValueError('Upgrade image conflicts with the file at its web-root URL')
    return {'image_sha256': sha256_file(path), 'image_size': os.path.getsize(path),
            'image_name': image_name, 'target_version': target_version,
            'server_ip': server_ip, 'base_config_after': base_after,
            'base_manifest': upgrade_base_manifest() if base_after else ''}


def upgrade_revision(inputs, device):
    target = [device.get(k, '') for k in ('ip', 'hostname', 'username', 'expected_mac', 'expected_serial')]
    return hashlib.sha256(json.dumps([inputs, target], sort_keys=True).encode()).hexdigest()


def action_upgrade_precheck():
    from parse_devices import SSH_USERNAME_RE
    from addressing import normalize_server_ref
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    if not isinstance(data, dict):
        error_json('Upgrade precheck request must be an object')
    devices = data.get('devices', [])
    target_version = data.get('target_version', '').strip()
    image_name = os.path.basename(data.get('image_name', ''))
    server_ip = data.get('server_ip', '').strip()
    if not devices or not target_version or not image_name or not server_ip:
        error_json('devices, target_version, image_name and server_ip are required')
    if not valid_os_image_name(image_name):
        error_json('Invalid image filename')
    try:
        server_ip = normalize_server_ref(server_ip)
    except ValueError as exc:
        error_json(f'Invalid image server: {exc}')
    if not isinstance(devices, list):
        error_json('Upgrade devices must be a list')
    try:
        inventory = load_canonical_inventory_bindings(include_monitored=True)
    except Exception as exc:
        error_json(f'Could not load current inventory: {exc}')
    canonical_devices = []
    for device in devices:
        if not isinstance(device, dict):
            error_json('Each upgrade device must be an object')
        username = str(device.get('username', 'cumulus')).strip()
        if not SSH_USERNAME_RE.fullmatch(username):
            error_json('Invalid SSH username')
        try:
            if 'mac' in device or 'serial' in device:
                require_selected_identity(device)
            canonical = canonicalize_inventory_target(device, inventory)
        except ValueError as exc:
            error_json(f'Upgrade target authorization failed: {exc}')
        canonical['username'] = username
        canonical_devices.append(canonical)
    try:
        with upgrade_coordinator_lock():
            inputs = upgrade_inputs(image_name, target_version, server_ip,
                                    data.get('base_config_after', True))
    except (ValueError, OSError) as exc:
        result_json({'success': True, 'results': [
            dict(dev, precheck_ok=False, precheck_revision='', checks=[str(exc)])
            for dev in canonical_devices
        ]})
    results = []
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = {
            executor.submit(
                run_upgrade_precheck, d, target_version, image_name, server_ip
            ): d for d in canonical_devices
        }
        for future in as_completed(futures):
            entry = future.result()
            entry['precheck_revision'] = (
                upgrade_revision(inputs, futures[future]) if entry['precheck_ok'] else ''
            )
            results.append(entry)
    results.sort(key=lambda x: x.get('hostname', ''))
    pairs, sharing, by_ip = mlag_pairs(results), segment_peers(results), {entry['ip']: entry for entry in results}
    for entry in results:
        if entry['ip'] in pairs:
            peer = by_ip[pairs[entry['ip']]]
            first = next((one['hostname'] for one, other in ((entry, peer), (peer, entry)) if goes_first(one['mlag'], other['mlag'])), '')
            entry['checks'].append(f"{entry['hostname']} and {peer['hostname']} are an MLAG pair: one after the other, "
                                   + f'{first} first, the secondary one, and ' * bool(first) + 'the second when the first is back in it')
        for other, shared in sharing.get(entry['ip'], {}).items():
            entry['checks'].append(f"{entry['hostname']} and {by_ip[other]['hostname']} have the Ethernet Segment{'s' * (len(shared) > 1)} of "
                                   f"{and_more(entry['segments'][esi]['port'] for esi in shared)}: one after the other, the second when the first is back in {'them' if len(shared) > 1 else 'it'}")
        if entry['precheck_ok'] and entry.get('mlag', {}) is None:
            entry['checks'].append('clagd gives no answer: whether its MLAG peer is among these switches is not known, and both can be upgraded at the same time')
        mlag = entry.get('mlag') or {'alive': True, 'alone': []}
        if entry['precheck_ok'] and not mlag['alive']:
            entry['checks'].append('clagd does not see its MLAG peer: no server of the pair has network while this switch is upgraded')
        elif entry['precheck_ok'] and mlag['alone']:
            entry['checks'].append(f"Up on this switch alone, and not on its MLAG peer: {and_more(mlag['alone'])}. "
                                   'No network there while it is upgraded')
        if entry['precheck_ok'] and entry.get('segments', {}) is None:
            entry['checks'].append('FRR gives no answer: whether another one of these switches has its Ethernet Segments is not known, and both can be upgraded at the same time')
        alone = sorted(one['port'] for one in (entry.get('segments') or {}).values() if one['up'] and not one['vteps'])
        if entry['precheck_ok'] and alone:
            entry['checks'].append(f'Ethernet Segments that no other switch has up: {and_more(alone)}. No network there while it is upgraded')
    result_json({'success': True, 'results': results})

def ensure_upgrade_jobs_dir():
    os.makedirs(UPGRADE_JOBS_DIR, exist_ok=True)
    try:
        # The scheduler comes here every minute.
        info = os.stat(UPGRADE_JOBS_DIR)
        if (info.st_uid, info.st_gid, info.st_mode & 0o7777) == (
                pwd.getpwnam(NFA_USER).pw_uid, grp.getgrnam('www-data').gr_gid, 0o2775):
            return
        subprocess.run(['sudo', 'chown', f'{NFA_USER}:www-data', UPGRADE_JOBS_DIR], capture_output=True, timeout=5)
        subprocess.run(['sudo', 'chmod', '2775', UPGRADE_JOBS_DIR], capture_output=True, timeout=5)
    except Exception:
        pass


@contextmanager
def upgrade_coordinator_lock():
    ensure_upgrade_jobs_dir()
    with exclusive_file_lock(os.path.join(UPGRADE_JOBS_DIR, '.coordinator.lock')):
        yield


def validate_upgrade_job_state(job, expected_id):
    """Validate persisted state at every list/load boundary.

    Missing schema_version is accepted only for completed historical jobs. An
    unfinished unversioned job must be reconciled by the installer before this
    runtime is activated; otherwise a direct status/worker call could bypass
    list_upgrade_jobs() and execute an unknown state-machine contract.
    """
    from parse_devices import SSH_USERNAME_RE
    if not isinstance(job, dict) or job.get('id') != expected_id or \
            not isinstance(job.get('devices'), list) or not job['devices']:
        raise ValueError('job schema/id mismatch')
    if not isinstance(job.get('complete'), bool):
        raise ValueError('job complete flag is invalid')
    schema_version = job.get('schema_version')
    if schema_version is None:
        if not job['complete']:
            raise ValueError('unfinished upgrade job has no supported schema version')
        # Truly old terminal records remain displayable. The immediately
        # previous current contract is field-compatible with v2 and is fully
        # validated below even though it predates the explicit version tag.
        if not {
                'image_size', 'image_sha256', 'ready', 'aliases_published',
                'onie_alias_snapshot', 'ztp_artifact', 'ztp_size',
                'ztp_sha256',
        }.intersection(job):
            return
    elif isinstance(schema_version, bool) or not isinstance(schema_version, int) or \
            schema_version != UPGRADE_JOB_SCHEMA_VERSION:
        raise ValueError('unsupported upgrade job schema version')

    # Installer-reconciled pre-v4 jobs are immutable terminal history, not
    # resumable v2 worker state. Keep that deliberately narrow subtype
    # viewable while requiring every native v2 job to carry the full contract.
    reconciliation = job.get('legacy_reconciliation')
    if reconciliation is not None:
        if not job['complete'] or not isinstance(reconciliation, dict) or \
                reconciliation.get('action') != 'expired-job-reconciled-for-update' or \
                not re.fullmatch(r'[0-9a-f]{64}', str(reconciliation.get('original_sha256', ''))) or \
                not isinstance(reconciliation.get('backup_file'), str) or \
                '/' in reconciliation['backup_file'] or '\\' in reconciliation['backup_file'] or \
                any(not isinstance(item, dict) or item.get('status') not in
                    ('done', 'failed', 'cancelled', 'blocked')
                    for item in job['devices']):
            raise ValueError('invalid reconciled legacy upgrade state')
        return

    required = {
        'created_at', 'target_version', 'image_name', 'image_size',
        'image_sha256', 'server_ip', 'batch_size', 'stop_on_failure',
        'base_config_after', 'timeout_seconds', 'cancelled', 'ready',
        'aliases_published', 'onie_alias_snapshot', 'worker_started_at',
        'worker_heartbeat', 'ztp_artifact', 'ztp_size', 'ztp_sha256',
    }
    missing = sorted(required.difference(job))
    if missing:
        raise ValueError('upgrade job is missing: ' + ', '.join(missing))

    def positive_int(value, label, maximum=None):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0 or \
                (maximum is not None and value > maximum):
            raise ValueError(f'invalid {label}')

    def timestamp_int(value, label):
        positive_int(value, label)
        if value > int(time.time()) + 300:
            raise ValueError(f'invalid {label}')

    timestamp_int(job['created_at'], 'created_at')
    timestamp_int(job['worker_started_at'], 'worker_started_at')
    timestamp_int(job['worker_heartbeat'], 'worker_heartbeat')
    positive_int(job['image_size'], 'image_size')
    positive_int(job['ztp_size'], 'ztp_size')
    positive_int(job['batch_size'], 'batch_size', 100)
    positive_int(job['timeout_seconds'], 'timeout_seconds', 7 * 86400)
    if job['complete']:
        timestamp_int(job.get('completed_at'), 'completed_at')
    for key in ('stop_on_failure', 'base_config_after', 'cancelled',
                'ready', 'aliases_published'):
        if not isinstance(job[key], bool):
            raise ValueError(f'invalid {key}')
    if job['ready'] != job['aliases_published']:
        raise ValueError('inconsistent readiness/alias state')
    if not re.fullmatch(r'[0-9][A-Za-z0-9._-]{0,99}', str(job['target_version'])) or \
            not re.fullmatch(r'[A-Za-z0-9_.-]+\.(?:bin|img|iso)', str(job['image_name'])) or \
            not re.fullmatch(r'[0-9a-f]{64}', str(job['image_sha256'])) or \
            not re.fullmatch(r'[0-9a-f]{64}', str(job['ztp_sha256'])) or \
            not is_valid_server_ref(str(job['server_ip'])):
        raise ValueError('invalid upgrade image/server metadata')
    expected_ztp = (
        f'provision-uploads/ztp-artifacts/{expected_id}.ztp'
    )
    if job['ztp_artifact'] != expected_ztp:
        raise ValueError('invalid upgrade ZTP artifact reference')
    snapshot = job['onie_alias_snapshot']
    expected_snapshot = {
        f'{scope}:{name}'
        for scope in ('uploads', 'web') for name in ONIE_ALIAS_NAMES
    }
    if not isinstance(snapshot, dict) or set(snapshot) != expected_snapshot or any(
            value is not None and (
                not isinstance(value, str) or
                not re.fullmatch(r'(?:provision-uploads/)?[A-Za-z0-9_.-]+', value)
            ) for value in snapshot.values()):
        raise ValueError('invalid ONIE alias rollback snapshot')

    statuses = {
        'queued', 'starting', 'upgrading', 'waiting_reboot',
        'done', 'failed', 'cancelled', 'blocked',
    }
    seen_ips = set()
    for item in job['devices']:
        if not isinstance(item, dict) or item.get('status') not in statuses:
            raise ValueError('invalid upgrade device state')
        try:
            from addressing import normalize_address
            ip = normalize_address(str(item.get('ip', '')))
        except ValueError as exc:
            raise ValueError('invalid upgrade device IP') from exc
        if ip in seen_ips:
            raise ValueError('duplicate upgrade device IP')
        seen_ips.add(ip)
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}',
                            str(item.get('hostname', ''))) or \
                not SSH_USERNAME_RE.fullmatch(str(item.get('username', ''))) or \
                item.get('target_version') != job['target_version']:
            raise ValueError('invalid upgrade device identity')
        raw_expected_mac = str(item.get('expected_mac', '') or '')
        expected_mac = normalize_identity_mac(raw_expected_mac)
        expected_serial = normalize_identity_serial(item.get('expected_serial', ''))
        if raw_expected_mac.strip() and not expected_mac:
            raise ValueError('upgrade device has invalid MAC identity evidence')
        if not expected_mac and not expected_serial:
            raise ValueError('upgrade device has no identity evidence')
        if item['status'] in ('starting', 'upgrading', 'waiting_reboot') and (
                not re.fullmatch(UPGRADE_JOB_ID_PATTERN,
                                 str(item.get('operation_id', ''))) or
                item.get('claimed_at') is None):
            raise ValueError('invalid active upgrade device state')
        for key in ('claimed_at', 'remote_prepared_at', 'launch_attempted_at',
                    'started_at', 'last_check', 'released_at'):
            if item.get(key) is not None:
                timestamp_int(item[key], key)
        if item['status'] in ('upgrading', 'waiting_reboot') and any(
                item.get(key) is None
                for key in ('remote_prepared_at', 'launch_attempted_at', 'started_at')):
            raise ValueError('invalid launched upgrade device state')
    all_terminal = all(
        item['status'] in ('done', 'failed', 'cancelled', 'blocked')
        for item in job['devices']
    )
    if job['complete'] and not all_terminal:
        raise ValueError('upgrade completion/device states disagree')


def strict_upgrade_json_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f'duplicate JSON key: {key}')
        value[key] = item
    return value


def read_upgrade_job_state(path):
    """Read one stable regular job without following a replacement symlink."""
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('upgrade job is not a regular file')
    flags = os.O_RDONLY | getattr(os, 'O_CLOEXEC', 0)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError('upgrade job changed while opening')
        chunks = []
        total = 0
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > 16 * 1024 * 1024:
                raise ValueError('upgrade job is unexpectedly large')
            chunks.append(chunk)
        after = os.lstat(path)
        if (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError('upgrade job changed while reading')
        return json.loads(
            b''.join(chunks).decode('utf-8'),
            object_pairs_hook=strict_upgrade_json_object,
        )
    finally:
        os.close(descriptor)


def list_upgrade_jobs(unfinished_only=False, strict=False):
    ensure_upgrade_jobs_dir()
    jobs = []
    try:
        names = os.listdir(UPGRADE_JOBS_DIR)
    except OSError as exc:
        if strict:
            raise RuntimeError(
                f'Upgrade job directory is unreadable: {exc}'
            ) from exc
        return jobs
    for name in names:
        match = re.fullmatch(f'({UPGRADE_JOB_ID_PATTERN})\\.json', name)
        if not match:
            if strict and name.endswith('.json'):
                raise RuntimeError(
                    f'Upgrade job state has an invalid filename: {name}'
                )
            continue
        try:
            job = read_upgrade_job_state(
                os.path.join(UPGRADE_JOBS_DIR, name)
            )
            validate_upgrade_job_state(job, match.group(1))
        except Exception as exc:
            if strict:
                raise RuntimeError(
                    f'Upgrade job state is unreadable: {name}: {exc}'
                ) from exc
            continue
        if unfinished_only and job.get('complete'):
            continue
        jobs.append(job)
    return jobs


def upgrade_job_is_open(job):
    """A running job, or one whose ONIE aliases still need their rollback."""
    return bool(not job.get('complete') or job.get('alias_rollback_failed'))


def uncertain_upgrade_devices(job, now=None):
    """Switches of a finished job whose installer may still be running.

    Each stays reserved through the artifact grace, or until an administrator
    has checked and released it.
    """
    completed_at = float(job.get('completed_at', 0) or 0)
    if not job.get('complete') or (completed_at and
            float(now or time.time()) - completed_at >= ZTP_ARTIFACT_GRACE_SECONDS):
        return []
    return [
        item for item in job.get('devices', [])
        if item.get('launch_attempted_at') and not item.get('released_at') and (
            item.get('launch_uncertain') or
            # A verified version proves the installer finished, even when a
            # later step such as Base Config ran into a timeout.
            item.get('current_version') != job.get('target_version') and
            'timeout' in str(item.get('error', '')).lower()
        )
    ]


def upgrade_job_holds_provision_resources(job, now=None):
    """Keep uncertain remote installers isolated through the artifact grace."""
    return upgrade_job_is_open(job) or bool(uncertain_upgrade_devices(job, now))


def same_upgrade_target(target, device):
    return any(device.get(key) and device[key].casefold() == str(target.get(key) or '').casefold()
               for key in ('ip', 'expected_mac', 'expected_serial'))


def reserved_upgrade_devices(jobs=None):
    """What the Upgrade tab lists for an administrator to check."""
    rows = []
    for job in list_upgrade_jobs(strict=True) if jobs is None else jobs:
        completed_at = int(job.get('completed_at') or 0)
        for item in uncertain_upgrade_devices(job):
            rows.append({
                'job_id': job['id'], 'hostname': item['hostname'], 'ip': item['ip'],
                'target_version': job['target_version'], 'error': item.get('error', ''),
                'until': completed_at + ZTP_ARTIFACT_GRACE_SECONDS if completed_at else 0,
            })
    return sorted(rows, key=lambda row: row['hostname'])


def upgrade_reservation_error(items):
    names = sorted({item['hostname'] for item in items})
    more = f' and {len(names) - 5} more' if len(names) > 5 else ''
    return (f'{", ".join(names[:5])}{more}: the last upgrade ended without a confirmed result, '
            'so an installation may still be running. Check the switch, then release it in Provision > Upgrade.')


def image_in_use_error(name):
    """Why an OS image has to stay as it is."""
    jobs = [job for job in list_upgrade_jobs(strict=True) if job.get('image_name') == name]
    if any(upgrade_job_is_open(job) for job in jobs):
        return 'This image is in use by an active upgrade job.'
    reserved = [item for job in jobs for item in uncertain_upgrade_devices(job)]
    return upgrade_reservation_error(reserved) if reserved else ''


def reserved_source_error(jobs, changed):
    """Why a mapping or config of these names and serials cannot change now."""
    changed = {str(value or '').rstrip('.').casefold() for value in changed} - {''}
    held = [item for job in jobs for item in uncertain_upgrade_devices(job)
            if changed & {item['hostname'].rstrip('.').casefold(),
                          str(item.get('expected_serial') or '').casefold()}]
    return upgrade_reservation_error(held) if held else ''


def reject_provision_source_change_during_upgrade(changed=()):
    """Keep mapping/config inputs stable for every device in one upgrade job.

    A running job locks all of them, a finished one only those of a switch
    whose result is not known.
    """
    try:
        jobs = list_upgrade_jobs(strict=True)
    except RuntimeError as exc:
        result_json({
            'success': False,
            'error_code': 'upgrade_state_invalid',
            'error': str(exc),
        })
    active = [job for job in jobs if upgrade_job_is_open(job)]
    if not active:
        reserved = reserved_source_error(jobs, changed)
        if reserved:
            result_json({'success': False, 'error_code': 'upgrade_reserved', 'error': reserved})
        return jobs
    newest = max(active, key=lambda item: int(item.get('created_at', 0)))
    result_json({
        'success': False,
        'error_code': 'upgrade_active',
        'error': 'Provisioning mappings/configs are locked while an upgrade job is active',
        'job': newest,
    })


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def upgrade_ztp_artifact_name(job_id):
    if not re.fullmatch(UPGRADE_JOB_ID_PATTERN, str(job_id or '')):
        raise ValueError('Invalid upgrade job id for ZTP artifact')
    return f'{job_id}.ztp'


def create_upgrade_ztp_artifact(job_id, content):
    """Publish the exact validated ZTP bytes used by one upgrade job."""
    name = upgrade_ztp_artifact_name(job_id)
    ensure_managed_directory(ZTP_ARTIFACTS_DIR, 0o775)
    path = os.path.join(ZTP_ARTIFACTS_DIR, name)
    if os.path.lexists(path):
        raise RuntimeError('Upgrade ZTP artifact already exists')
    try:
        write_managed_text(path, content, 0o644)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return {
        'ztp_artifact': f'provision-uploads/ztp-artifacts/{name}',
        'ztp_size': os.path.getsize(path),
        'ztp_sha256': sha256_file(path),
    }


def upgrade_ztp_artifact_path(job):
    relative = str(job.get('ztp_artifact', ''))
    try:
        expected_name = upgrade_ztp_artifact_name(job.get('id', ''))
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    expected_relative = f'provision-uploads/ztp-artifacts/{expected_name}'
    if relative != expected_relative:
        raise RuntimeError('Upgrade job has no valid pinned ZTP artifact')
    return os.path.join(ZTP_ARTIFACTS_DIR, expected_name)


def verify_upgrade_job_ztp(job):
    path = upgrade_ztp_artifact_path(job)
    if not os.path.isfile(path):
        raise RuntimeError('Pinned upgrade ZTP artifact is no longer available')
    if os.path.getsize(path) != int(job.get('ztp_size', -1)):
        raise RuntimeError('Pinned upgrade ZTP artifact size changed')
    if sha256_file(path) != job.get('ztp_sha256'):
        raise RuntimeError('Pinned upgrade ZTP artifact content changed')


def verify_upgrade_job_preserve_hook(job):
    """Keep older queued jobs from dispatching their full provisioning script.

    Do not rewrite pinned artifacts: a switch may already have staged one.
    Already-dispatched jobs can still be monitored through completion.
    """
    verify_upgrade_job_ztp(job)
    with open(upgrade_ztp_artifact_path(job), 'r') as handle:
        content = handle.read()
    try:
        validate_upgrade_preserve_hook_content(content)
    except ValueError as exc:
        raise RuntimeError(
            'This job uses an older provisioning hook. Create a new upgrade '
            'job to preserve the saved configuration; automatic launch is blocked.'
        ) from exc


def cleanup_upgrade_ztp_artifact(job):
    try:
        path = upgrade_ztp_artifact_path(job)
    except RuntimeError:
        return
    try:
        os.unlink(path)
        return True
    except FileNotFoundError:
        return True
    except PermissionError:
        result = subprocess.run(
            ['sudo', '-u', NFA_USER, 'rm', '-f', path],
            capture_output=True, text=True, timeout=10,
        )
        return result.returncode == 0 and not os.path.lexists(path)
    except OSError:
        return False


def gc_upgrade_ztp_artifacts(jobs=None, now=None):
    """Remove only unreferenced/terminal artifacts after a reboot-safe grace."""
    if not os.path.isdir(ZTP_ARTIFACTS_DIR):
        return {'removed': [], 'errors': []}
    now = float(now or time.time())
    jobs = list_upgrade_jobs(strict=True) if jobs is None else jobs
    keep = set()
    for job in jobs:
        try:
            name = upgrade_ztp_artifact_name(job.get('id', ''))
        except ValueError:
            continue
        completed_at = float(job.get('completed_at', 0) or 0)
        if upgrade_job_holds_provision_resources(job, now) or \
                not completed_at or \
                now - completed_at < ZTP_ARTIFACT_GRACE_SECONDS:
            keep.add(name)

    removed = []
    errors = []
    for name in os.listdir(ZTP_ARTIFACTS_DIR):
        if not re.fullmatch(f'{UPGRADE_JOB_ID_PATTERN}\\.ztp', name) or name in keep:
            continue
        path = os.path.join(ZTP_ARTIFACTS_DIR, name)
        try:
            if now - os.path.getmtime(path) < ZTP_ARTIFACT_GRACE_SECONDS:
                continue
        except OSError as exc:
            errors.append(f'{name}: {exc}')
            continue
        synthetic = {
            'id': name[:-4],
            'ztp_artifact': f'provision-uploads/ztp-artifacts/{name}',
        }
        if cleanup_upgrade_ztp_artifact(synthetic):
            removed.append(name)
        else:
            errors.append(f'{name}: could not remove artifact')
    if errors:
        print('ZTP artifact cleanup warning: ' + '; '.join(errors), file=sys.stderr)
    return {'removed': removed, 'errors': errors}

def job_path(job_id):
    if not re.fullmatch(UPGRADE_JOB_ID_PATTERN, str(job_id or '')):
        error_json('Invalid job id')
    return os.path.join(UPGRADE_JOBS_DIR, f'{job_id}.json')

@contextmanager
def upgrade_job_lock(job_id):
    """Serialize API, cancellation and worker access to one job."""
    ensure_upgrade_jobs_dir()
    lock_path = job_path(job_id) + '.lock'
    handle = open(lock_path, 'a+')
    try:
        try:
            os.chmod(lock_path, 0o664)
        except OSError:
            pass
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()

def save_upgrade_job(job):
    ensure_upgrade_jobs_dir()
    validate_upgrade_job_state(job, str(job.get('id', '')))
    path = job_path(job['id'])
    fd, tmp = tempfile.mkstemp(prefix=f'.{job["id"]}.', suffix='.tmp', dir=UPGRADE_JOBS_DIR)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(job, f, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o664)
        os.replace(tmp, path)
        os.chmod(path, 0o664)
        try:
            dir_fd = os.open(UPGRADE_JOBS_DIR, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

def load_upgrade_job(job_id):
    path = job_path(job_id)
    if not os.path.exists(path):
        error_json('Upgrade job not found')
    try:
        job = read_upgrade_job_state(path)
        validate_upgrade_job_state(job, job_id)
        return job
    except Exception as exc:
        error_json(f'Upgrade job state is invalid: {exc}')

def launch_upgrade_worker(job_id):
    """Start a browser-independent worker; its lifetime lock prevents duplicates."""
    env = os.environ.copy()
    for key in ('CONTENT_LENGTH', 'CONTENT_TYPE', 'QUERY_STRING', 'REQUEST_METHOD'):
        env.pop(key, None)
    proc = subprocess.Popen(
        ['/bin/bash', PROVISION_API_SCRIPT, '--upgrade-worker', job_id],
        env=env,
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    return proc.pid

def _start_upgrade_for_device(dev, image_url, ztp_url, operation_id):
    ip = dev.get('ip')
    if time.time() >= dev.get('launch_deadline', float('inf')):
        return False, 'Upgrade launch timeout. Create a new job.', True
    username = dev.get('username', 'cumulus')
    for kind in ('image', 'ztp'):
        if not re.fullmatch(r'[a-f0-9]{64}', str(dev.get(kind + '_sha256', ''))) or \
                not isinstance(dev.get(kind + '_size'), int) or dev[kind + '_size'] <= 0:
            return False, 'Missing approved upgrade artifact metadata', False
    from files_by_hand import guard_shell
    from upgrade_management import probe_shell
    recovery = check_upgrade_management_recovery(dev, operation_id, image_url, ztp_url)
    if recovery.get('error'):
        return False, recovery['error'], False
    if recovery.get('already_started'):
        return True, 'NFA_UPGRADE_ALREADY_STARTED', False
    expected = recovery.get('expected')
    startup_argument = '/etc/nvue.d/startup.yaml'
    snapshot_env = snapshot_child_cleanup = snapshot_transfer = snapshot_failed_cleanup = ''
    if expected and expected['family'] == 6:
        # The preceding SSH call saved NVUE, then validated that exact file on
        # the collector. Bind dispatch to its checksum and actual return path;
        # no second save may change that validated configuration.
        # Pin the exact validated bytes: a later manual NVUE save cannot alter
        # the file consumed by the asynchronous installer.
        save_and_guard = ('test -s /etc/nvue.d/startup.yaml\n'
                          'NFA_STARTUP_FILE="$(\n' + probe_shell(expected, pin=True) + ')"\n' + r'''
cleanup_startup_snapshot() {
  sudo -n rm -f -- "$NFA_STARTUP_FILE"
  sudo -n rmdir -- "${NFA_STARTUP_FILE%/*}" 2>/dev/null || true
}
trap cleanup_startup_snapshot EXIT
echo NFA_MGMT_GUARD_OK
''')
        startup_argument = '"$NFA_STARTUP_FILE"'
        snapshot_env = ' NFA_STARTUP_FILE="$NFA_STARTUP_FILE"'
        snapshot_child_cleanup = '  rm -f -- "$NFA_STARTUP_FILE"\n  rmdir -- "${NFA_STARTUP_FILE%/*}" 2>/dev/null || true\n'
        snapshot_transfer = 'trap - EXIT\n'
        snapshot_failed_cleanup = '  cleanup_startup_snapshot\n'
    else:
        save_and_guard = 'sudo nv config save\ntest -s /etc/nvue.d/startup.yaml\n'
        if expected:
            # A DNS name can select another family/address on a second SSH
            # connection. Never allow that to bypass the IPv6 recovery check.
            save_and_guard = probe_shell(expected) + save_and_guard
    remote = 'set -e\n' + remote_identity_guard_shell(
        dev.get('expected_mac', ''), dev.get('expected_serial', '')
    ) + '\n' + r'''
IMAGE_URL="$1"
ZTP_URL="$2"
OPERATION_ID="$3"

# A worker can die after the remote process starts but before local state is
# committed.  Reusing the persisted operation ID makes that retry idempotent.
current_operation="$(sudo cat /tmp/nfa-upgrade.operation 2>/dev/null || true)"
if [ "$current_operation" != "$OPERATION_ID" ]; then
  if pgrep -f '/usr/cumulus/bin/onie-install' >/dev/null 2>&1; then
    echo "another NFA upgrade operation is already running" >&2
    exit 75
  fi
  # Exit/log files belong to the previous operation. Keeping them would make
  # the new ID look "already started" before onie-install is dispatched.
  sudo rm -f /tmp/nfa-upgrade.exit /tmp/nfa-upgrade.log
fi
if [ "$current_operation" = "$OPERATION_ID" ]; then
  if pgrep -f '/usr/cumulus/bin/onie-install' >/dev/null 2>&1 || \
     [ -s /tmp/nfa-upgrade.exit ]; then
    echo NFA_UPGRADE_ALREADY_STARTED
    exit 0
  fi
fi
# Recheck in the installer session too. Another process can finish an
# upgrade after the collector's last observation.
__NFA_VERSION_GUARD__
# Verify both HTTP resources from this switch before configuration changes or
# dispatch. IPv6 transport does not imply the image server is reachable over
# the same family; only a successful HTTP request establishes that path.
for resource in "$IMAGE_URL" "$ZTP_URL"; do
  curl --globoff --fail --silent --show-error --connect-timeout 5 \
    --max-time 10 --head -- "$resource" >/dev/null
done
# Check staging space before changing NVUE or creating an operation marker.
# Round up the two payloads and leave 1 MiB for metadata and filesystem blocks.
# Beside our copy onie-install makes one in /tmp and moves it to
# /var/lib/cumulus. It does not notice a copy that was cut off by a full disk:
# the switch would restart into half an installer. With SecureBoot its check of
# the signature, up to Cumulus Linux 5.17, splits the image into three more in
# /var/tmp, and calls it unsigned when they do not fit.
split=0
if LC_ALL=C mokutil --sb-state 2>/dev/null | grep -q "SecureBoot enabled" &&
   grep -q "^[^#]*> .tmpdir/unsigned-image" /usr/cumulus/bin/check-secure-boot 2>/dev/null; then split=3; fi
short=$({ LC_ALL=C df -Pk /var/tmp /tmp /var/lib/cumulus || true; } | awk -v need=__NFA_STAGE_KIB__ -v split_need=$split '
  NR > 1 { at = $NF; free[at] = $4; if (NR < 4 || at != copy && at != split_at) sum[at] += need; if (NR == 3) copy = at }
  NR == 2 && split_need { sum[at] += split_need * need; split_at = at }     # gone before the third row fills
  END {
    if (NR != 4) print "/var/tmp, /tmp or /var/lib/cumulus cannot be read"
    else for (at in sum) if (free[at] !~ /^[0-9]+$/ || free[at] + 0 < sum[at]) print at " has " free[at] " KiB, needs " sum[at]
  }')
if [ -n "$short" ]; then
  echo "Insufficient or unknown free space for the upgrade: $short" >&2
  exit 1
fi
__NFA_SAVE_AND_MANAGEMENT_GUARD__
sudo rm -f /tmp/nfa-upgrade.exit /tmp/nfa-upgrade.log
printf '%s\n' "$OPERATION_ID" | sudo tee /tmp/nfa-upgrade.operation >/dev/null
echo NFA_UPGRADE_DISPATCHING
sudo -n env IMAGE_URL="$IMAGE_URL" ZTP_URL="$ZTP_URL"__NFA_SNAPSHOT_ENV__ nohup bash -c '
  # A HEAD request only proves reachability. Stage both payloads privately
  # and pass the same bytes we verified to ONIE, without another URL fetch.
  (
    set -eu
    stage=$(mktemp -d /var/tmp/nfa-install.XXXXXXXX)
    cleanup_stage() {
      rm -f -- "$stage/image.bin" "$stage/ztp.sh"
      rmdir -- "$stage"
    }
    trap cleanup_stage EXIT
    curl --globoff --fail --silent --show-error --connect-timeout 5 --max-time 900 \
      --max-filesize __NFA_IMAGE_SIZE__ --output "$stage/image.bin" -- "$IMAGE_URL"
    printf "%s  %s\n" __NFA_IMAGE_HASH__ "$stage/image.bin" | sha256sum -c -
    curl --globoff --fail --silent --show-error --connect-timeout 5 --max-time 30 \
      --max-filesize __NFA_ZTP_SIZE__ --output "$stage/ztp.sh" -- "$ZTP_URL"
    printf "%s  %s\n" __NFA_ZTP_HASH__ "$stage/ztp.sh" | sha256sum -c -
    /usr/cumulus/bin/onie-install -fa -i "$stage/image.bin" -z "$stage/ztp.sh" -t __NFA_STARTUP_ARGUMENT__
  )
  rc=$?
__NFA_SNAPSHOT_CHILD_CLEANUP__
  if [ "$rc" -eq 0 ]; then
    reboot
    rc=$?
  fi
  printf "%s\n" "$rc" >/tmp/nfa-upgrade.exit
  exit "$rc"
' >/tmp/nfa-upgrade.log 2>&1 </dev/null &
pid=$!
__NFA_SNAPSHOT_TRANSFER__
sleep 1
if ! kill -0 "$pid" 2>/dev/null; then
  wait "$pid" || true
  tail -20 /tmp/nfa-upgrade.log 2>/dev/null || true
__NFA_SNAPSHOT_FAILED_CLEANUP__
  exit 1
fi
echo NFA_UPGRADE_STARTED
'''.replace('__NFA_SAVE_AND_MANAGEMENT_GUARD__', guard_shell('install', CONFIGURED_BY_FILES + '. Nothing was changed.') + save_and_guard)
    target = dev.get('target_version')
    guard = ''
    if target:
        guard = (
            "version=$(sed -n 's/^VERSION_ID=//p' /etc/os-release | tr -d '\"')\n"
            "test -n \"$version\" || { echo 'Missing OS version' >&2; exit 1; }\n"
            f'if [ "$version" = {shlex.quote(target)} ]; then echo NFA_AT_TARGET; exit 0; fi'
        )
    for kind in ('image', 'ztp'):
        remote = remote.replace(f'__NFA_{kind.upper()}_HASH__', dev[kind + '_sha256'])
        remote = remote.replace(f'__NFA_{kind.upper()}_SIZE__', str(dev[kind + '_size']))
    needed_kib = 1024 + sum((dev[key] + 1023) // 1024 for key in ('image_size', 'ztp_size'))
    remote = remote.replace('__NFA_STAGE_KIB__', str(needed_kib))
    remote = remote.replace('__NFA_VERSION_GUARD__', guard)
    remote = remote.replace('__NFA_SNAPSHOT_ENV__', snapshot_env)
    remote = remote.replace('__NFA_STARTUP_ARGUMENT__', startup_argument)
    remote = remote.replace('__NFA_SNAPSHOT_CHILD_CLEANUP__', snapshot_child_cleanup)
    remote = remote.replace('__NFA_SNAPSHOT_TRANSFER__', snapshot_transfer)
    remote = remote.replace('__NFA_SNAPSHOT_FAILED_CLEANUP__', snapshot_failed_cleanup)
    if time.time() >= dev.get('launch_deadline', float('inf')):
        return False, 'Upgrade launch timeout. Create a new job.', True
    try:
        r = subprocess.run(
            ['sudo', '-u', NFA_USER, 'ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
             '-o', 'StrictHostKeyChecking=no', '-o', 'UserKnownHostsFile=/dev/null',
             '-o', 'LogLevel=ERROR', f'{username}@{ip}', 'bash -s --',
             shlex.quote(image_url), shlex.quote(ztp_url), operation_id],
            input=remote, capture_output=True, text=True, timeout=50
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ''
        stderr = exc.stderr or ''
        if isinstance(stdout, bytes):
            stdout = stdout.decode('utf-8', 'replace')
        if isinstance(stderr, bytes):
            stderr = stderr.decode('utf-8', 'replace')
        detail = (stderr or stdout or 'Upgrade launch timed out').strip()[:300]
        return False, detail, True
    except Exception as exc:
        return False, str(exc)[:300], True
    if r.returncode == 0 and 'NFA_AT_TARGET' in r.stdout.splitlines():
        return True, 'NFA_AT_TARGET', False
    started = (
        r.returncode == 0 and
        ('NFA_UPGRADE_STARTED' in r.stdout or
         'NFA_UPGRADE_ALREADY_STARTED' in r.stdout)
    )
    detail = (r.stderr or r.stdout).strip()[:300]
    # SSH can lose the entire response, including the dispatch marker.
    # An empty successful response also cannot prove the installer stopped.
    ambiguous = not started and (r.returncode in (0, 255) or r.returncode < 0)
    return started, detail, ambiguous


def start_upgrade_for_device(dev, image_url, ztp_url, operation_id):
    """Reauthorize inventory and live identity in the launch SSH session."""
    try:
        with canonical_device_mutation(dev, upgrade_operation=operation_id) as canonical:
            return _start_upgrade_for_device(
                canonical, image_url, ztp_url, operation_id
            )
    except Exception as exc:
        return False, f'Target authorization failed: {exc}'[:300], False


def _prepare_upgrade_operation(dev, operation_id):
    """Idempotently reserve the remote operation marker before launch."""
    ip = dev.get('ip')
    username = dev.get('username', 'cumulus')
    remote = 'set -e\n' + remote_identity_guard_shell(
        dev.get('expected_mac', ''), dev.get('expected_serial', '')
    ) + '\n' + r'''
OPERATION_ID="$1"
current_operation="$(sudo cat /tmp/nfa-upgrade.operation 2>/dev/null || true)"
if [ "$current_operation" != "$OPERATION_ID" ]; then
  if pgrep -f '/usr/cumulus/bin/onie-install' >/dev/null 2>&1; then
    echo "another NFA upgrade operation is already running" >&2
    exit 75
  fi
  sudo rm -f /tmp/nfa-upgrade.exit /tmp/nfa-upgrade.log
fi
printf '%s\n' "$OPERATION_ID" | sudo tee /tmp/nfa-upgrade.operation >/dev/null
test "$(sudo cat /tmp/nfa-upgrade.operation)" = "$OPERATION_ID"
echo NFA_UPGRADE_PREPARED
'''
    try:
        result = subprocess.run(
            [
                'sudo', '-u', NFA_USER, 'ssh', '-o', 'BatchMode=yes',
                '-o', 'ConnectTimeout=8', '-o', 'StrictHostKeyChecking=no',
                '-o', 'UserKnownHostsFile=/dev/null', '-o', 'LogLevel=ERROR',
                f'{username}@{ip}', 'bash -s --', operation_id,
            ],
            input=remote, capture_output=True, text=True, timeout=20,
        )
        ok = result.returncode == 0 and 'NFA_UPGRADE_PREPARED' in result.stdout
        return ok, (result.stderr or result.stdout).strip()[:300]
    except Exception as exc:
        return False, str(exc)[:300]


def prepare_upgrade_operation(dev, operation_id):
    """Reauthorize inventory and live identity before reserving a launch."""
    try:
        with canonical_device_mutation(dev, upgrade_operation=operation_id) as canonical:
            return _prepare_upgrade_operation(canonical, operation_id)
    except Exception as exc:
        return False, f'Target authorization failed: {exc}'[:300]


def verify_upgrade_job_image(job):
    """Ensure every batch uses the exact image captured when the job began."""
    image_path = resolve_os_image_path(job.get('image_name', ''))
    if not image_path:
        raise RuntimeError('Upgrade image is no longer available')
    actual_size = os.path.getsize(image_path)
    if actual_size != int(job.get('image_size', -1)):
        raise RuntimeError('Upgrade image size changed after the job started')
    actual_hash = sha256_file(image_path)
    if actual_hash != job.get('image_sha256'):
        raise RuntimeError('Upgrade image content changed after the job started')
    if not ensure_provision_root_link(job['image_name']):
        raise RuntimeError('Upgrade image conflicts with the file at its web-root URL')


_known_hosts_lock = threading.Lock()


def forget_host_key(address):
    """Drop the old host key of a switch that NFA saw come back with a new system.

    Nothing else notices the change, but the Console refuses such a switch
    until somebody removes the old key by hand.
    """
    with _known_hosts_lock:     # ssh-keygen replaces the whole file
        try:
            subprocess.run(['sudo', '-u', NFA_USER, 'ssh-keygen', '-R', address],
                           capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass


def observe_upgrade_target(dev):
    """Probe the switch that the inventory assigns to this upgrade.

    A rebooting switch keeps the probe waiting for its SSH timeout, and every
    request of the page needs the inventory lock. Hold it only to read the
    assignment, before the probe and again before its answer counts.
    """
    def assigned():
        with inventory_shared_lock():
            return canonicalize_inventory_target(
                dev, _load_canonical_inventory_bindings_unlocked(include_monitored=True))
    try:
        info = get_device_version(assigned())
        assigned()
        return info
    except Exception as exc:
        return {'identity_error': f'Cannot verify upgrade target: {exc}'[:300]}


def start_claimed_upgrade(job, dev, image_url, ztp_url):
    """Authorize, launch and merge one crash-safe `starting` claim."""
    job_id = job['id']
    operation_id = dev.get('operation_id', '')
    # Artifact pins are job-level data, never values from device selection.
    dev = dict(dev, **{k: job[k] for k in ('image_sha256', 'image_size', 'ztp_sha256', 'ztp_size')})

    def current_device(current):
        return next(
            (item for item in current.get('devices', [])
             if item.get('ip') == dev.get('ip')),
            None,
        )

    with upgrade_job_lock(job_id):
        current = load_upgrade_job(job_id)
        current_dev = current_device(current)
        if current_dev is None:
            return dict(dev, status='failed', error='Device disappeared from upgrade job')
        launch_attempted = bool(current_dev.get('launch_attempted_at'))
        if current.get('cancelled') and not launch_attempted:
            current_dev['status'] = 'cancelled'
            current_dev.pop('operation_id', None)
            finalize_upgrade_job(current)
            save_upgrade_job(current)
            return dict(current_dev)
        if current_dev.get('status') != 'starting' or \
           current_dev.get('operation_id') != operation_id:
            return dict(current_dev)
        # A recovered worker can encounter a prepared operation long after
        # the maintenance window. Never extend the claim on a retry.
        dev['launch_deadline'] = min(
            current_dev.get('launch_attempted_at') or current_dev['claimed_at'],
            current_dev['claimed_at'],
        ) + current['timeout_seconds']
        if time.time() >= dev['launch_deadline']:
            current_dev.update(status='failed', error='Upgrade launch timeout. Verify the device and create a new job.')
            if launch_attempted:
                current_dev['launch_uncertain'] = True
            finalize_upgrade_job(current)
            save_upgrade_job(current)
            return dict(current_dev)
        if not launch_attempted:
            try:
                verify_upgrade_job_preserve_hook(current)
                if current.get('base_config_after') and (
                        current.get('base_manifest') != upgrade_base_manifest()):
                    raise ValueError('Base Config changed since Precheck. Create a new job.')
            except (RuntimeError, ValueError, OSError) as exc:
                current_dev['status'] = 'failed'
                current_dev['error'] = str(exc)
                finalize_upgrade_job(current)
                save_upgrade_job(current)
                return dict(current_dev)
        if current.get('stop_on_failure', True) and any(
            item.get('status') == 'failed' for item in current.get('devices', [])
        ) and not launch_attempted:
            current_dev['status'] = 'blocked'
            current_dev['error'] = 'Blocked after an earlier upgrade failure'
            current_dev.pop('operation_id', None)
            finalize_upgrade_job(current)
            save_upgrade_job(current)
            return dict(current_dev)
        remote_prepared = bool(current_dev.get('remote_prepared_at'))

    # Establish the operation marker first. Repeating this after a crash is
    # harmless and proves that a later persisted launch authorization belongs
    # to this exact job/device operation.
    if not remote_prepared:
        prepared, prepare_detail = prepare_upgrade_operation(dev, operation_id)
        with upgrade_job_lock(job_id):
            current = load_upgrade_job(job_id)
            current_dev = current_device(current)
            if current_dev is None:
                return dict(dev, status='failed', error='Device disappeared from upgrade job')
            if current_dev.get('status') != 'starting' or \
               current_dev.get('operation_id') != operation_id:
                return dict(current_dev)
            if current.get('cancelled') and not current_dev.get('launch_attempted_at'):
                current_dev['status'] = 'cancelled'
                current_dev.pop('operation_id', None)
                finalize_upgrade_job(current)
                save_upgrade_job(current)
                return dict(current_dev)
            if not prepared:
                current_dev['prepare_attempts'] = int(
                    current_dev.get('prepare_attempts', 0)
                ) + 1
                current_dev['message'] = (
                    'Waiting to prepare upgrade operation: ' +
                    (prepare_detail or 'SSH unavailable')
                )[:500]
                if time.time() - float(current_dev.get('claimed_at', time.time())) > 300:
                    current_dev['status'] = 'failed'
                    current_dev['error'] = current_dev['message']
                save_upgrade_job(current)
                return dict(current_dev)
            current_dev['remote_prepared_at'] = int(time.time())
            current_dev.pop('prepare_attempts', None)
            launch_attempted = bool(current_dev.get('launch_attempted_at'))
            save_upgrade_job(current)

    if launch_attempted:
        info = observe_upgrade_target(dev)
        if info.get('identity_error'):
            launch_status = 'failed'
            ok, detail = False, info['identity_error']
        elif info.get('current_version') == job['target_version']:
            launch_status = 'upgrading'
            ok, detail = True, 'Target version detected after worker recovery'
        elif not info.get('reachable'):
            launch_status = 'waiting_reboot'
            ok, detail = True, 'Launch state uncertain; waiting for device reboot'
        elif info.get('upgrade_operation') != operation_id:
            launch_status = 'failed'
            ok = False
            detail = (
                'Previous launch was not confirmed and the device returned '
                'without the target version; automatic relaunch was blocked'
            )
        else:
            try:
                verify_upgrade_job_preserve_hook(job)
            except RuntimeError:
                # The old installer may already be running. Continue observing
                # it, but never retry an unconfirmed legacy dispatch.
                ok, ambiguous = False, True
                detail = (
                    'Monitoring an earlier upgrade launch; automatic relaunch '
                    'with the older provisioning hook is blocked'
                )
            else:
                ok, detail, ambiguous = start_upgrade_for_device(
                    dev, image_url, ztp_url, operation_id
                )
            launch_status = 'upgrading' if ok else (
                'waiting_reboot' if ambiguous else 'failed'
            )
    else:
        info = observe_upgrade_target(dev)
        with upgrade_job_lock(job_id):
            current = load_upgrade_job(job_id)
            current_dev = current_device(current)
            if current_dev is None:
                return dict(dev, status='failed', error='Device disappeared from upgrade job')
            if current_dev.get('status') != 'starting' or \
               current_dev.get('operation_id') != operation_id:
                return dict(current_dev)
            if current.get('cancelled'):
                current_dev['status'] = 'cancelled'
                current_dev.pop('operation_id', None)
                finalize_upgrade_job(current)
                save_upgrade_job(current)
                return dict(current_dev)
            version = info.get('current_version')
            if not version or version == job['target_version']:
                if version:
                    current_dev.update(status='done', current_version=version,
                                       message='Already at target. Installation skipped.')
                else:
                    current_dev.update(status='failed', error=info.get('identity_error')
                                       or info.get('error') or 'Cannot verify current version')
                finalize_upgrade_job(current)
                save_upgrade_job(current)
                return dict(current_dev)
            attempted_at = int(time.time())
            if attempted_at >= dev['launch_deadline']:
                current_dev.update(status='failed', error='Upgrade launch timeout. Create a new job.')
                finalize_upgrade_job(current)
                save_upgrade_job(current)
                return dict(current_dev)
            current_dev['launch_attempted_at'] = attempted_at
            current_dev['started_at'] = attempted_at
            save_upgrade_job(current)
        ok, detail, ambiguous = start_upgrade_for_device(
            dev, image_url, ztp_url, operation_id
        )
        # Once authorization is persisted, a lost SSH response is ambiguous:
        # the device may already be rebooting. Let version/marker probes decide
        # instead of reporting a false immediate failure.
        launch_status = 'upgrading' if ok else (
            'waiting_reboot' if ambiguous else 'failed'
        )

    with upgrade_job_lock(job_id):
        current = load_upgrade_job(job_id)
        current_dev = current_device(current)
        if current_dev is None:
            return dict(dev, status='failed', error='Device disappeared from upgrade job')
        if current_dev.get('status') != 'starting':
            return dict(current_dev)
        current_dev['status'] = launch_status
        if ok and detail == 'NFA_AT_TARGET':
            current_dev.update(status='done', current_version=job['target_version'],
                               message='Already at target. Installation skipped.')
        elif launch_status == 'waiting_reboot':
            current_dev['launch_uncertain'] = True
            current_dev['message'] = detail or 'Launch response unavailable; waiting for reboot'
            current_dev.pop('error', None)
        elif ok:
            current_dev['message'] = detail or 'Upgrade command started'
            current_dev.pop('error', None)
            current_dev.pop('launch_uncertain', None)
        else:
            current_dev['error'] = detail or 'Failed to start upgrade'
            if launch_attempted:
                # This failure cannot disprove the preceding dispatch.
                current_dev['launch_uncertain'] = True
        save_upgrade_job(current)
        return dict(current_dev)

PAIR_PATIENCE_SECONDS = 15 * 60


def learn_pairs(job):
    """Which switches of a job stand for each other, asked before the first one goes, and the bonds that both of them have up.

    None when one of them gave no answer: all are asked again, three times at most.
    """
    devices = job['devices']
    with ThreadPoolExecutor(max_workers=10) as executor:
        infos = [dict(info, ip=dev['ip']) for dev, info in zip(devices, executor.map(observe_upgrade_target, devices))]
    if job.get('pairs_asked', 0) < 3 and any(not info.get('reachable') or None in (info.get('mlag', ''), info.get('segments', '')) for info in infos):
        job['pairs_asked'] = job.get('pairs_asked', 0) + 1
        return None
    pairs, sharing, by_ip = mlag_pairs(infos), segment_peers(infos), {info['ip']: info for info in infos}
    known = {ip: {'segments': others} for ip, others in sharing.items()}
    for ip, peer in pairs.items():
        known.setdefault(ip, {})['mlag'] = {'peer': peer, 'both': by_ip[ip]['mlag']['both'], 'second': goes_first(by_ip[peer]['mlag'], by_ip[ip]['mlag'])}
    return known


def may_leave_its_peers(job, dev, now):
    """Whether a queued switch may go. The servers of an MLAG pair, or of an Ethernet Segment, have no network when all its switches are away.

    The second one waits until the first is through, and until it sees the first again and has none of the bonds for itself
    that both had before: a server that is off has no link on either. After 15 minutes without that something is wrong with
    the first, and the second is not touched. Of an MLAG pair the secondary switch goes first, as NVIDIA's guide has it.
    """
    known, devices = job.get('pairs', {}).get(dev['ip'], {}), {item['ip']: item for item in job['devices']}
    mlag, segments = known.get('mlag') or {}, known.get('segments') or {}
    gone = []
    for ip in (mlag.get('peer'), *segments):
        peer = devices.get(ip)
        if peer is None:
            continue
        if peer['status'] in ('starting', 'upgrading', 'waiting_reboot'):
            dev['message'] = f"Waits for {peer['hostname']}, " + ('its MLAG peer' if ip == mlag.get('peer') else 'which has the same Ethernet Segments')
            return False
        if peer.get('launch_attempted_at'):
            gone.append(peer)
        elif peer['status'] == 'queued' and ip == mlag.get('peer') and mlag.get('second'):
            dev['message'] = f"Waits for {peer['hostname']}, its MLAG peer: the secondary switch goes first"
            return False
    said = observe_upgrade_target(dev) if gone else {}
    for peer in gone:
        if peer['ip'] == mlag.get('peer'):
            place, seen = 'its MLAG pair', said.get('mlag')
            alone = sorted(set(mlag['both']) & set(seen['alone'])) if seen else []
            why = 'clagd gives no answer' if not seen else 'clagd sees no peer' if not seen['alive'] else alone and f'{and_more(alone)} up on this switch alone'
        else:
            place, seen = 'the Ethernet Segments that both have', said.get('segments')
            alone = sorted(seen[esi]['port'] for esi, vteps in segments[peer['ip']].items() if esi in seen and seen[esi]['up'] and not set(vteps) <= set(seen[esi]['vteps'])) if seen else []
            why = 'FRR gives no answer' if seen is None else alone and f'{and_more(alone)} up on this switch alone'
        if not why:
            continue
        dev['message'] = f"Waits until {peer['hostname']} is back in {place}"
        if now - dev.setdefault('pair_wait_since', int(now)) >= PAIR_PATIENCE_SECONDS:
            dev.pop('message')
            dev.update(status='failed', error=f"Not upgraded: {peer['hostname']} is not back in {place} 15 minutes after its own upgrade ({why})")
        return False
    dev.pop('message', None)
    dev.pop('pair_wait_since', None)
    return True


def update_upgrade_job(job):
    now = time.time()
    # A newly persisted job is not claimable until its ONIE aliases and pinned
    # artifacts have been published successfully by action_upgrade_start.
    if job.get('ready', True) is False:
        return job
    from addressing import http_url
    image_url = http_url(job['server_ip'], job['image_name'])
    ztp_path = str(job.get('ztp_artifact', '')).lstrip('/')
    ztp_url = http_url(job['server_ip'], ztp_path)

    # A queued device is first committed as `starting` with an operation ID.
    # Only a later worker pass performs the irreversible remote launch.  This
    # closes the crash window that previously left a launched device queued.
    starting = [d for d in job['devices'] if d['status'] == 'starting']
    if starting:
        try:
            with upgrade_coordinator_lock():
                with upgrade_job_lock(job['id']):
                    live = load_upgrade_job(job['id'])
                if live.get('complete') or not live.get('ready'):
                    return live
                verify_upgrade_job_image(job)
                verify_upgrade_job_ztp(job)
                verify_onie_alias_ownership(live)
                if len(ensure_onie_symlinks(job.get('image_name', ''))) != \
                        len(ONIE_ALIAS_NAMES):
                    raise RuntimeError('Could not verify ONIE fallback image aliases')
            # Upload/delete reject images used by an unfinished job, so the
            # coordinator is needed only for the hash snapshot—not slow SSH.
            for dev in starting:
                # The durable record may have cleared launch_uncertain after
                # observing the previous launch. Do not merge stale flags.
                current = start_claimed_upgrade(job, dev, image_url, ztp_url)
                dev.clear()
                dev.update(current)
        except Exception as exc:
            # A dispatch can fail after launch_attempted_at was durably
            # committed but before the caller received the device snapshot.
            # Recover from the job record, not from stale in-memory claims.
            with upgrade_job_lock(job['id']):
                persisted = load_upgrade_job(job['id'])
            by_ip = {d['ip']: d for d in persisted['devices']}
            for dev in starting:
                if dev.get('status') == 'starting':
                    saved = by_ip[dev['ip']]
                    dev.clear()
                    dev.update(saved)
                    if dev['status'] != 'starting':
                        continue
                    if dev.get('launch_attempted_at'):
                        # The installer might already be running. Continue
                        # monitoring it even if artifact checks now fail.
                        dev.update(status='waiting_reboot', launch_uncertain=True,
                                   message=('Checking previous launch: ' + str(exc))[:500])
                    else:
                        dev.update(status='failed', error=str(exc)[:500])

    # Refresh active devices.
    for dev in job['devices']:
        if dev['status'] not in ('upgrading', 'waiting_reboot'):
            continue
        if now - dev.get('started_at', now) >= job.get('timeout_seconds', 3600):
            dev['status'] = 'failed'
            dev['error'] = 'Upgrade timeout'
            continue
        info = observe_upgrade_target(dev)
        if info.get('identity_error'):
            dev.update(status='failed', launch_uncertain=True, error=info['identity_error'])
            continue
        dev['last_check'] = int(now)
        dev['reachable'] = info.get('reachable', False)
        dev['current_version'] = info.get('current_version', dev.get('current_version', ''))
        if info.get('upgrade_exit') not in (None, 0) and (
            info.get('current_version') != job['target_version'] or
            info.get('upgrade_operation') == dev.get('operation_id')
        ):
            dev['status'] = 'failed'
            detail = info.get('upgrade_log') or 'onie-install exited before reaching target version'
            dev['error'] = f"Upgrade command exited ({info['upgrade_exit']}): {detail}"[:500]
            continue
        if info.get('reachable') and dev.get('launch_uncertain') and \
           info.get('current_version') != job['target_version']:
            if info.get('upgrade_operation') == dev.get('operation_id'):
                # Same operation marker: retrying the remote wrapper is
                # idempotent (it either observes the running/exited process or
                # launches the prepared operation that never started).
                dev['status'] = 'starting'
                dev['message'] = 'Rechecking prepared upgrade launch'
                continue
            dev['status'] = 'failed'
            dev['error'] = (
                'Upgrade launch could not be confirmed after the device returned '
                'on its previous version'
            )
            continue
        if info.get('current_version') == job['target_version']:
            # A matching live version is authoritative proof that an ambiguous
            # launch completed. Do not keep the whole provisioning surface
            # locked for the artifact grace period after verified success.
            dev.pop('launch_uncertain', None)
            dev.pop('message', None)
            forget_host_key(dev['ip'])
            if job.get('base_config_after', True):
                files = list(FILE_DEPLOY_MAP)
                res = deploy_to_device(dict(dev, base_manifest=job.get('base_manifest', '')),
                                       files, True, upgrade_operation=dev['operation_id'])
                if res.get('success'):
                    dev['status'] = 'done'
                    dev['message'] = 'Upgraded and base config deployed'
                else:
                    dev['status'] = 'failed'
                    dev['error'] = 'Upgrade OK, base config failed: ' + res.get('error', '')
            else:
                dev['status'] = 'done'
                dev['message'] = 'Upgraded'
        else:
            dev['status'] = 'waiting_reboot'

    active = [
        d for d in job['devices']
        if d['status'] in ('starting', 'upgrading', 'waiting_reboot')
    ]
    failed = [d for d in job['devices'] if d['status'] == 'failed']
    if job.get('cancelled'):
        for d in job['devices']:
            if d['status'] == 'queued':
                d['status'] = 'cancelled'
                d.pop('message', None)
        finalize_upgrade_job(job, now)
        return job
    if job.get('stop_on_failure', True) and failed:
        for d in job['devices']:
            if d['status'] == 'queued':
                d['status'] = 'blocked'
                d.pop('message', None)
        finalize_upgrade_job(job, now)
        return job
    slots = max(0, int(job.get('batch_size', 1)) - len(active))
    queued = [d for d in job['devices'] if d['status'] == 'queued']
    if 'pairs' not in job and len(queued) > 1:
        pairs = learn_pairs(job)
        if pairs is None:
            return job
        job['pairs'] = pairs
    for dev in queued:
        # Also without a free place: the 15 minutes begin when the first of a pair is through
        if not may_leave_its_peers(job, dev, now) or not slots:
            continue
        slots -= 1
        dev['status'] = 'starting'
        dev['operation_id'] = str(uuid.uuid4())
        dev['claimed_at'] = int(now)
    finalize_upgrade_job(job, now)
    return job

def finalize_upgrade_job(job, now=None):
    if all(d['status'] in ('done', 'failed', 'cancelled', 'blocked') for d in job['devices']):
        job['complete'] = True
        job.setdefault('completed_at', int(now or time.time()))

def run_upgrade_worker(job_id):
    """Advance a persisted upgrade job until terminal, independently of UI polling."""
    ensure_upgrade_jobs_dir()
    worker_lock_path = job_path(job_id) + '.worker.lock'
    worker_lock = open(worker_lock_path, 'a+')
    operation_stack = ExitStack()
    operation_locked = False
    try:
        try:
            os.chmod(worker_lock_path, 0o664)
        except OSError:
            pass
        try:
            fcntl.flock(worker_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return

        while True:
            try:
                # Hold the per-job lock only for state snapshots/commits. Device
                # SSH, version probes and base deployment happen outside it so
                # Status and Cancel remain responsive.
                with upgrade_job_lock(job_id):
                    job = load_upgrade_job(job_id)
                    if job.get('complete'):
                        return
                    if job.get('ready', True) is False:
                        return
                    # Preserve long running batches, but don't claim untouched
                    # devices after the worker itself was absent for a timeout.
                    last = job.get('worker_heartbeat') or job.get('created_at')
                    if last and time.time() - last >= job.get('timeout_seconds', 3600):
                        for item in job['devices']:
                            if item.get('status') == 'queued':
                                item.update(status='blocked', error='Upgrade worker expired. Create a new job.')
                        finalize_upgrade_job(job)
                    job['worker_heartbeat'] = int(time.time())
                    job.pop('worker_error', None)
                    job.pop('restart_at', None)
                    job.pop('restart_attempts', None)
                    save_upgrade_job(job)
                    if job.get('complete'):
                        return
                if not operation_locked:
                    # Retain the global lock through reboot and verification,
                    # including gaps between SSH calls. Nested device work on
                    # this worker thread reuses it without taking a second fd.
                    operation_stack.enter_context(fabric_operation_lock(exclusive=True))
                    operation_locked = True
                updated = update_upgrade_job(job)
                with upgrade_job_lock(job_id):
                    current = load_upgrade_job(job_id)
                    if current.get('complete') or \
                            current.get('ready', True) is False:
                        return
                    if current.get('cancelled'):
                        updated['cancelled'] = True
                        current_by_ip = {
                            item.get('ip'): item
                            for item in current.get('devices', [])
                        }
                        for item in updated['devices']:
                            current_item = current_by_ip.get(item.get('ip'), {})
                            # Cancel may have won while the worker was probing
                            # or merely claiming a queued device. Preserve that
                            # terminal state instead of committing `starting`.
                            if current_item.get('status') == 'cancelled' and \
                               item.get('status') in ('queued', 'starting'):
                                item['status'] = 'cancelled'
                                item.pop('operation_id', None)
                            elif item['status'] == 'queued':
                                item['status'] = 'cancelled'
                                item.pop('message', None)
                        finalize_upgrade_job(updated)
                    updated['worker_heartbeat'] = int(time.time())
                    save_upgrade_job(updated)
                    if updated.get('complete'):
                        return
            except Exception as exc:
                try:
                    with upgrade_job_lock(job_id):
                        job = load_upgrade_job(job_id)
                        job['worker_heartbeat'] = int(time.time())
                        job['worker_error'] = str(exc)[:300]
                        save_upgrade_job(job)
                except Exception:
                    pass
            time.sleep(15)
    finally:
        operation_stack.close()
        try:
            fcntl.flock(worker_lock.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        worker_lock.close()

ONIE_ALIAS_NAMES = (
    'onie-installer-x86_64',
    'onie-installer-x86_64-mlnx',
    'onie-installer',
)


def snapshot_onie_aliases():
    """Capture app-managed symlink targets so a failed start can roll back."""
    snapshot = {}
    for directory in (PROVISION_UPLOAD_DIR, WEB_ROOT):
        for name in ONIE_ALIAS_NAMES:
            path = os.path.join(directory, name)
            if not os.path.lexists(path):
                snapshot[path] = None
            elif os.path.islink(path):
                snapshot[path] = os.readlink(path)
            else:
                raise RuntimeError(
                    f'Refusing to replace non-symlink ONIE alias: {path}'
                )
    return snapshot


def serialize_onie_alias_snapshot(snapshot):
    """Persist only the six known alias targets; never persist arbitrary paths."""
    serialized = {}
    expected_keys = set()
    for scope, directory in (
        ('uploads', PROVISION_UPLOAD_DIR), ('web', WEB_ROOT)
    ):
        for name in ONIE_ALIAS_NAMES:
            key = f'{scope}:{name}'
            expected_keys.add(key)
            path = os.path.join(directory, name)
            if path not in snapshot:
                raise RuntimeError('ONIE alias snapshot is incomplete')
            target = snapshot[path]
            if target is not None and not re.fullmatch(
                r'(?:provision-uploads/)?[A-Za-z0-9_.-]+', target
            ):
                raise RuntimeError('ONIE alias snapshot has an unsafe target')
            serialized[key] = target
    if set(serialized) != expected_keys:
        raise RuntimeError('ONIE alias snapshot schema mismatch')
    return serialized


def deserialize_onie_alias_snapshot(serialized):
    if not isinstance(serialized, dict):
        raise RuntimeError('Upgrade job has no ONIE alias rollback snapshot')
    snapshot = {}
    expected_keys = set()
    for scope, directory in (
        ('uploads', PROVISION_UPLOAD_DIR), ('web', WEB_ROOT)
    ):
        for name in ONIE_ALIAS_NAMES:
            key = f'{scope}:{name}'
            expected_keys.add(key)
            if key not in serialized:
                raise RuntimeError('ONIE alias rollback snapshot is incomplete')
            target = serialized[key]
            if target is not None and (
                not isinstance(target, str) or
                not re.fullmatch(
                    r'(?:provision-uploads/)?[A-Za-z0-9_.-]+', target
                )
            ):
                raise RuntimeError('ONIE alias rollback target is unsafe')
            snapshot[os.path.join(directory, name)] = target
    if set(serialized) != expected_keys:
        raise RuntimeError('ONIE alias rollback snapshot schema mismatch')
    return snapshot


def verify_onie_alias_ownership(job):
    """Allow our publication or an interrupted transition from our snapshot."""
    snapshot = deserialize_onie_alias_snapshot(job.get('onie_alias_snapshot'))
    for path, target in snapshot_onie_aliases().items():
        if target is None:
            continue
        expected = {job['image_name']}
        if os.path.dirname(path) == WEB_ROOT:
            expected.add(os.path.relpath(
                os.path.join(PROVISION_UPLOAD_DIR, os.path.basename(path)), WEB_ROOT
            ))
        if not job.get('aliases_published') or job.get('alias_rollback_failed'):
            expected.add(snapshot[path])
        if target not in expected:
            raise RuntimeError(f'ONIE alias changed outside this upgrade: {path}')


def _publish_symlink(path, target):
    directory = os.path.dirname(path)
    staged = os.path.join(
        directory, f'.{os.path.basename(path)}.{uuid.uuid4().hex}.tmp'
    )
    try:
        if not os.path.lexists(path):
            os.symlink(target, path)
            return True
        if not os.path.islink(path):
            return False
        if os.readlink(path) == target:
            return True
        os.symlink(target, staged)
        if not os.path.islink(path):
            os.unlink(staged)
            return False
        os.replace(staged, path)
        return True
    except Exception:
        try:
            if os.path.lexists(staged):
                os.unlink(staged)
        except OSError:
            pass
        command = ('if [ -L {path} ]; then ln -sfn -- {target} {path}; '
                   'else ln -sT -- {target} {path}; fi').format(
                       target=shlex.quote(target), path=shlex.quote(path))
        result = subprocess.run(
            ['sudo', '-u', NFA_USER, 'bash', '-c', command],
            capture_output=True, text=True, timeout=10,
        )
        return result.returncode == 0 and os.path.islink(path) and \
            os.readlink(path) == target


def restore_onie_aliases(snapshot):
    errors = []
    for path, target in snapshot.items():
        try:
            if target is None:
                if os.path.islink(path):
                    try:
                        os.unlink(path)
                    except PermissionError:
                        result = subprocess.run(
                            ['sudo', '-u', NFA_USER, 'bash', '-c',
                             f'test -L {shlex.quote(path)} && rm -f -- {shlex.quote(path)}'],
                            capture_output=True, text=True, timeout=10,
                        )
                        if result.returncode != 0 or os.path.lexists(path):
                            raise RuntimeError('could not remove replacement symlink')
                elif os.path.lexists(path):
                    raise RuntimeError('replacement is not a symlink')
            elif not _publish_symlink(path, target):
                raise RuntimeError('could not restore symlink')
        except Exception as exc:
            errors.append(f'{path}: {exc}')
    if errors:
        print('ONIE alias rollback warning: ' + '; '.join(errors), file=sys.stderr)
    return not errors


def ensure_onie_symlinks(image_name):
    """Point the generic ONIE HTTP-discovery fallback names at the selected upgrade image.

    Some switches, after `onie-install -fa`, reboot into ONIE and re-run the default HTTP
    "waterfall" discovery against the image-server root instead of using the -i URL. That waterfall
    always descends to the arch / silicon-vendor / generic names, so serving those (as symlinks to
    the chosen image) makes the upgrade robust. Generic only — NO per-platform hardcoding — so it
    covers every x86_64 NVIDIA/Mellanox switch (SN2201, SN5600D, ...) uniformly:
      onie-installer-x86_64-mlnx  (silicon-vendor fallback — all Spectrum switches)
      onie-installer-x86_64       (arch fallback — all x86_64)
      onie-installer              (final generic)
    Extension-less only: ONIE tries "<name>" before "<name>.bin" at every level, so these are
    served first — and they don't collide with the OS-image list (which globs *.bin).
    """
    if not valid_os_image_name(image_name):
        return []
    image_path = resolve_os_image_path(image_name)
    if not image_path:
        return []
    # Only the extension-less names: ONIE requests "<name>" before "<name>.bin" at every waterfall
    # level, so the plain names are always served first. Skipping the .bin variants also keeps them
    # out of the OS-image list (which globs *.bin).
    created = []
    persistent_image = os.path.dirname(os.path.realpath(image_path)) == os.path.realpath(PROVISION_UPLOAD_DIR)
    if persistent_image and not ensure_provision_root_link(image_name):
        return []
    snapshot_onie_aliases()  # Check all six paths before publishing any.
    for n in ONIE_ALIAS_NAMES:
        target = image_name
        if persistent_image:
            link = os.path.join(PROVISION_UPLOAD_DIR, n)
            if not _publish_symlink(link, image_name):
                continue
            target = os.path.relpath(link, WEB_ROOT)
        if _publish_symlink(os.path.join(WEB_ROOT, n), target):
            created.append(n)
    return created


def upgrade_literal_shell_word(value):
    """Read one shell literal without expanding variables or running shell code."""
    # Quick Settings uses single quotes for passwords and double quotes with
    # escaped dollar/backtick characters for public keys. Also accept adjacent
    # quoted fragments (for example the escaped apostrophe in a password).
    atom = r"'[^'\r\n]*'|\"(?:[^\"\\$`\r\n]|\\[\"\\$`])*\"|\\[^\r\n]|[A-Za-z0-9_@%+=:,./-]"
    if not isinstance(value, str) or not re.fullmatch(rf'(?:{atom})+', value):
        raise ValueError('Upgrade access settings must be literal Quick Settings values')
    parts = []
    for match in re.finditer(atom, value):
        token = match.group(0)
        if token.startswith("'"):
            parts.append(token[1:-1])
        elif token.startswith('"'):
            # shlex deliberately keeps backslashes before $ and ` inside
            # double quotes; Bash does not. Decode only literal escapes here.
            parts.append(re.sub(r'\\(["\\$`])', r'\1', token[1:-1]))
        elif token.startswith('\\'):
            parts.append(token[1:])
        else:
            parts.append(token)
    result = ''.join(parts)
    if any(c in result for c in '\r\n\x00'):
        raise ValueError('Invalid upgrade access setting')
    return result


def upgrade_literal_assignment(content, name):
    matches = re.findall(rf'^\s*{re.escape(name)}=(.*)$', content, re.MULTILINE)
    if len(matches) != 1:
        raise ValueError(f'Upgrade script must contain one literal {name} setting')
    return upgrade_literal_shell_word(matches[0].strip())


def render_upgrade_preserve_hook(public_key, password, target_release, server_ip,
                                 hashed=False, tells_nvue=True):
    """Build the entire supported post-install program; site script code is never copied.

    hashed=True renders hook version 3: the Quick Settings line carried a crypt
    hash, applied with "chpasswd -e". NVUE does not see that, and its restored
    configuration can have the password of the factory: then it is told. Version 2
    did not do that; version 1 handles clear-text input.
    Keep each NFA hook format byte-stable for jobs that pin the rendered file.
    """
    from addressing import normalize_server_ref
    server_ip = normalize_server_ref(server_ip)
    if not re.fullmatch(r'[0-9][A-Za-z0-9._-]{0,99}', target_release):
        raise ValueError('Invalid upgrade target release')
    if not password or len(password) > 128 or any(c in password for c in '\r\n\x00'):
        raise ValueError('Invalid cumulus password in Quick Settings')
    if hashed and not re.fullmatch(r'\$[A-Za-z0-9]+\$[A-Za-z0-9./$=,-]+', password):
        raise ValueError('Invalid cumulus password hash in Quick Settings')
    if any(c in public_key for c in '\r\n\x00') or not ztp_script_public_key(
            'KEY=' + shlex.quote(public_key)):
        raise ValueError('Invalid SSH key in Quick Settings')
    settings = ''.join(f'{name}={shlex.quote(value)}\n' for name, value in (
        ('IMAGE_SERVER_HOSTNAME', server_ip),
        ('CUMULUS_TARGET_RELEASE', target_release),
        ('KEY', public_key),
        ('CUMULUS_PASSWORD_HASH' if hashed else 'CUMULUS_PASSWORD', password),
    ))
    told = ''
    if hashed:
        version, set_password = '2', '"cumulus:$CUMULUS_PASSWORD_HASH" | chpasswd -e'
        if tells_nvue:
            version, told = '3', '''    # The next "nv config apply" would bring back the password of the factory
    if grep -qsF -- ''' + shlex.quote(FACTORY_PASSWORD_HASH) + ''' /etc/nvue.d/startup.yaml &&
        [ -x /usr/lib/cumulus/reconcile_password_with_nvue.sh ]; then
        PAM_USER=cumulus /usr/lib/cumulus/reconcile_password_with_nvue.sh ||
            echo 'NVUE was not told the password of cumulus' >&2
    fi
'''
    else:
        version, set_password = '1', '"cumulus:$CUMULUS_PASSWORD" | chpasswd'
    return '''#!/bin/bash
# CUMULUS-AUTOPROVISIONING
# NFA_UPGRADE_HOOK_VERSION=''' + version + '''
# Upgrade only: the installer restores the saved NVUE startup.yaml.
# Only literal access settings are copied from the site's ZTP Quick Settings.
''' + settings + r'''
function install_authorized_key(){
    local directory="$1"
    local owner="$2"
    local group="$3"
    local authorized_keys="$directory/authorized_keys"

    mkdir -p "$directory" || return 1
    chmod 700 "$directory" || return 1
    touch "$authorized_keys" || return 1
    if ! grep -Fqx -- "$KEY" "$authorized_keys"; then
        if [ -s "$authorized_keys" ] &&
            [ "$(tail -c 1 "$authorized_keys" | wc -l)" -eq 0 ]; then
            printf '\n' >> "$authorized_keys" || return 1
        fi
        printf '%s\n' "$KEY" >> "$authorized_keys" || return 1
    fi
    chmod 600 "$authorized_keys" || return 1
    chown "$owner:$group" "$directory" "$authorized_keys" || return 1
}

function install_cumulus_sudoers(){
    local target=/etc/sudoers.d/10_cumulus
    local staged=""
    staged=$(mktemp /etc/sudoers.d/.10_cumulus.XXXXXX) || return 1
    if ! printf '%s\n' 'cumulus ALL=(ALL) NOPASSWD:ALL' > "$staged" ||
        ! chmod 440 "$staged"; then
        rm -f "$staged"
        return 1
    fi
    if command -v visudo >/dev/null 2>&1 && ! visudo -cf "$staged" >/dev/null; then
        rm -f "$staged"
        return 1
    fi
    mv -f "$staged" "$target"
}

function main(){
    umask 077
    # Restore access locally even when the image server is no longer reachable.
    # Never fetch a provisioning config or change the restored NVUE settings.
    if ! install_authorized_key /root/.ssh root root ||
        ! install_authorized_key /home/cumulus/.ssh cumulus cumulus; then
        echo 'Failed to restore the collector SSH key' >&2
        return 1
    fi
    if ! install_cumulus_sudoers; then
        echo 'Failed to restore the cumulus sudoers policy' >&2
        return 1
    fi
    if ! passwd -x 99999 cumulus ||
        ! printf '%s\n' ''' + set_password + r'''; then
        echo 'Failed to restore the cumulus password' >&2
        return 1
    fi
''' + told + r'''    echo 'Upgrade access setup complete; saved NVUE configuration preserved.'
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
'''


def validate_upgrade_preserve_hook_content(content):
    """Reject old provisioning hooks and modified/custom programs before dispatch."""
    # Versions 3 and 2 carry a crypt hash for "chpasswd -e"; version 2 is that of
    # jobs from before NFA 0.1.89. Version 1 is the clear-text form pinned by jobs
    # that started from an older saved script.
    tells_nvue = isinstance(content, str) and '\n# NFA_UPGRADE_HOOK_VERSION=3\n' in content
    hashed = tells_nvue or isinstance(content, str) and '\n# NFA_UPGRADE_HOOK_VERSION=2\n' in content
    if not isinstance(content, str) or not (
            hashed or '\n# NFA_UPGRADE_HOOK_VERSION=1\n' in content):
        raise ValueError('Pinned upgrade hook predates config preservation; start a new upgrade job')
    secret = 'CUMULUS_PASSWORD_HASH' if hashed else 'CUMULUS_PASSWORD'
    actual = {name: upgrade_literal_assignment(content, name) for name in (
        'KEY', secret, 'CUMULUS_TARGET_RELEASE', 'IMAGE_SERVER_HOSTNAME',
    )}
    expected = render_upgrade_preserve_hook(
        actual['KEY'], actual[secret], actual['CUMULUS_TARGET_RELEASE'],
        actual['IMAGE_SERVER_HOSTNAME'], hashed=hashed, tells_nvue=tells_nvue,
    )
    if content != expected:
        raise ValueError('Pinned upgrade hook is not the managed config-preserving program')
    return content


def prepare_upgrade_post_install_script(content, server_ip):
    """Keep startup.yaml authoritative and restore access without running fresh ZTP.

    v2/v3 (including customized ping helpers) are inputs for literal credentials
    only. Their main function, downloads, config replacement and installer logic
    never enter the upgrade artifact. Fresh-device ZTP stays unchanged.
    """
    validate_ztp_script_content(content)
    key = upgrade_literal_assignment(content, 'KEY')
    target = upgrade_literal_assignment(content, 'CUMULUS_TARGET_RELEASE')
    # "chpasswd -e" lines carry a crypt hash; the bare form is the clear-text
    # password of a script saved before hashes were stored.
    password_lines = re.findall(
        r'^\s*echo\s+(.+?)\s*\|\s*chpasswd(\s+-e)?\s*$', content, re.MULTILINE,
    )
    if len(password_lines) != 1:
        raise ValueError('Apply and save Quick Settings: one literal cumulus password is required')
    account_password = upgrade_literal_shell_word(password_lines[0][0])
    if not account_password.startswith('cumulus:'):
        raise ValueError('Quick Settings password must belong to cumulus')
    hook = render_upgrade_preserve_hook(
        key, account_password[8:], target, server_ip,
        hashed=bool(password_lines[0][1]),
    )
    validate_ztp_script_content(hook)
    validate_upgrade_preserve_hook_content(hook)
    return hook


def action_upgrade_start():
    from parse_devices import SSH_USERNAME_RE
    from addressing import normalize_server_ref
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    if not isinstance(data, dict):
        error_json('Upgrade request must be an object')
    devices = data.get('devices', [])
    target_version = data.get('target_version', '').strip()
    image_name = os.path.basename(data.get('image_name', ''))
    server_ip = data.get('server_ip', '').strip()
    if not devices or not target_version or not image_name or not server_ip:
        error_json('devices, target_version, image_name and server_ip are required')
    if not re.fullmatch(r'[0-9][A-Za-z0-9._-]{0,99}', target_version):
        error_json('Invalid target version')
    for flag in ('stop_on_failure', 'base_config_after'):
        if flag in data and not isinstance(data[flag], bool):
            error_json(f'{flag} must be true or false')
    if not valid_os_image_name(image_name):
        error_json('Invalid image filename')
    try:
        server_ip = normalize_server_ref(server_ip)
    except ValueError as exc:
        error_json(f'Invalid image server: {exc}')
    image_path = resolve_os_image_path(image_name)
    if not image_path:
        error_json('Selected image not found on server')
    if os.path.getsize(image_path) <= 0:
        error_json('Selected image is empty')
    detected_version = image_version_from_name(image_name)
    if detected_version and detected_version != target_version:
        error_json(f'Target version {target_version} does not match selected image version {detected_version}')
    if not os.path.exists(ZTP_SCRIPT_FILE):
        error_json('cumulus-ztp.sh not found in web root')
    with open(ZTP_SCRIPT_FILE, 'r') as f:
        ztp_content = f.read()
    try:
        validate_ztp_script_content(ztp_content)
    except ValueError as exc:
        error_json(
            'cumulus-ztp.sh is not a valid ZTP Bash script. '
            f'Apply Quick Settings and save it before upgrade: {exc}'
        )
    if not is_current_ztp_template(ztp_content):
        error_json(
            'cumulus-ztp.sh uses a legacy or incomplete template. '
            'Apply Quick Settings, confirm the hardened-template upgrade, '
            'and save before starting device upgrade.'
        )
    if '__TARGET_OS_VERSION__' in ztp_content:
        error_json('cumulus-ztp.sh still contains placeholders. Apply Quick Settings and save ZTP script before upgrade.')
    if not ztp_script_public_key(ztp_content):
        error_json('cumulus-ztp.sh has no SSH key. Generate/import SSH key, Apply to Script, then Save before upgrade.')
    script_target = ztp_script_static_setting(
        ztp_content, 'CUMULUS_TARGET_RELEASE'
    )
    if script_target != target_version:
        error_json(
            f'ZTP target {script_target or "is invalid"} does not match '
            f'the selected upgrade target {target_version}. Use the image '
            'from the ZTP tab and save the script before upgrade.'
        )
    # The override belongs only to this job's immutable post-install artifact;
    # DHCP and the saved site-wide script retain their original server.
    try:
        ztp_content = prepare_upgrade_post_install_script(ztp_content, server_ip)
    except ValueError as exc:
        error_json(f'Upgrade post-install script is invalid: {exc}')

    try:
        batch_size = max(1, min(int(data.get('batch_size', 1) or 1), 100))
    except (TypeError, ValueError):
        error_json('Upgrade batch size must be a number from 1 to 100')

    normalized_devices = []
    seen_ips = set()
    if not isinstance(devices, list):
        error_json('Upgrade devices must be a list')
    try:
        inventory = load_canonical_inventory_bindings(include_monitored=True)
    except Exception as exc:
        error_json(f'Could not load current inventory: {exc}')
    for d in devices:
        if not isinstance(d, dict):
            error_json('Each upgrade device must be an object')
        username = str(d.get('username', 'cumulus')).strip()
        if not SSH_USERNAME_RE.fullmatch(username):
            error_json('Invalid SSH username')
        try:
            require_selected_identity(d)
            item = canonicalize_inventory_target(d, inventory)
        except ValueError as exc:
            error_json(f'Upgrade target authorization failed: {exc}')
        ip = item['ip']
        if ip in seen_ips:
            error_json(f'Duplicate upgrade device IP: {ip}')
        seen_ips.add(ip)
        # A browser row can contain state from an earlier job. Never take
        # launch markers, timestamps or operation IDs from a selection.
        item = {key: item[key] for key in ('hostname', 'expected_mac', 'expected_serial',
                'role', 'precheck_revision') if key in item}
        item['ip'] = ip
        item['username'] = username
        item['status'] = 'queued'
        item['target_version'] = target_version
        normalized_devices.append(item)

    with upgrade_coordinator_lock():
        try:
            all_jobs = list_upgrade_jobs(strict=True)
        except RuntimeError as exc:
            error_json(str(exc))
        gc_upgrade_ztp_artifacts(all_jobs)
        active_jobs = [job for job in all_jobs if upgrade_job_is_open(job)]
        if active_jobs:
            active = max(active_jobs, key=lambda item: int(item.get('created_at', 0)))
            result_json({
                'success': False,
                'error_code': 'upgrade_active',
                'error': 'Another upgrade job is already active',
                'job': active,
            })
        reserved = [item for job in all_jobs for item in uncertain_upgrade_devices(job)
                    if any(same_upgrade_target(item, device) for device in normalized_devices)]
        if reserved:
            result_json({'success': False, 'error_code': 'upgrade_reserved',
                         'error': upgrade_reservation_error(reserved),
                         'reserved': reserved_upgrade_devices(all_jobs)})

        try:
            inputs = upgrade_inputs(image_name, target_version, server_ip,
                                    data.get('base_config_after', True))
        except (ValueError, OSError) as exc:
            error_json(str(exc))
        for item in normalized_devices:
            if item.pop('precheck_revision', '') != upgrade_revision(inputs, item):
                error_json('Missing Precheck or upgrade inputs changed. Run Precheck again.')
        if not ensure_provision_root_link(image_name):
            error_json('Upgrade image conflicts with the file at its web-root URL')
        try:
            alias_snapshot = snapshot_onie_aliases()
            serialized_alias_snapshot = serialize_onie_alias_snapshot(
                alias_snapshot
            )
        except Exception as exc:
            error_json('Could not snapshot ONIE aliases: ' + str(exc)[:300])

        now = int(time.time())
        job = {
            'schema_version': UPGRADE_JOB_SCHEMA_VERSION,
            'id': str(uuid.uuid4()),
            'created_at': now,
            **inputs,
            'batch_size': batch_size,
            'stop_on_failure': data.get('stop_on_failure', True),
            'timeout_seconds': 3600,
            'complete': False,
            'cancelled': False,
            'ready': False,
            'aliases_published': False,
            'onie_alias_snapshot': serialized_alias_snapshot,
            'worker_started_at': now,
            'worker_heartbeat': now,
            'devices': normalized_devices,
        }
        try:
            job.update(create_upgrade_ztp_artifact(job['id'], ztp_content))
            with upgrade_job_lock(job['id']):
                save_upgrade_job(job)
        except Exception as exc:
            cleanup_upgrade_ztp_artifact(job)
            error_json('Could not pin the validated ZTP script: ' + str(exc)[:300])

        try:
            # The exact image URL is primary, but ONIE waterfall aliases are
            # published transactionally for platforms that fall back to them.
            aliases = ensure_onie_symlinks(image_name)
            if len(aliases) != len(ONIE_ALIAS_NAMES):
                raise RuntimeError('Could not publish all ONIE fallback image aliases')
            job['aliases_published'] = True
            job['ready'] = True
            with upgrade_job_lock(job['id']):
                save_upgrade_job(job)
        except Exception as exc:
            rollback_ok = True
            if alias_snapshot is not None:
                rollback_ok = restore_onie_aliases(alias_snapshot)
            with upgrade_job_lock(job['id']):
                job = load_upgrade_job(job['id'])
                for item in job['devices']:
                    if item['status'] == 'queued' or (
                        item['status'] == 'starting' and
                        not item.get('launch_attempted_at')
                    ):
                        item['status'] = 'blocked'
                job['worker_error'] = 'Could not publish ONIE aliases: ' + str(exc)[:200]
                if not rollback_ok:
                    job['alias_rollback_failed'] = True
                finalize_upgrade_job(job)
                save_upgrade_job(job)
            if not rollback_ok:
                result_json({'success': False, 'error_code': 'upgrade_rollback_required',
                             'error': job['worker_error'], 'job': job})
            error_json(job['worker_error'] + '; no device upgrade was started')
        try:
            launch_upgrade_worker(job['id'])
        except Exception as exc:
            rollback_ok = True
            if alias_snapshot is not None:
                rollback_ok = restore_onie_aliases(alias_snapshot)
            with upgrade_job_lock(job['id']):
                job = load_upgrade_job(job['id'])
                for item in job['devices']:
                    if item['status'] == 'queued' or (
                        item['status'] == 'starting' and
                        not item.get('launch_attempted_at')
                    ):
                        item['status'] = 'blocked'
                job['worker_error'] = 'Could not start upgrade worker: ' + str(exc)[:200]
                if not rollback_ok:
                    job['alias_rollback_failed'] = True
                finalize_upgrade_job(job)
                save_upgrade_job(job)
            if not rollback_ok:
                result_json({'success': False, 'error_code': 'upgrade_rollback_required',
                             'error': job['worker_error'], 'job': job})
            error_json(job['worker_error'] + '; no device upgrade was started')
    result_json({'success': True, 'job': job})

def action_upgrade_status():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    job_id = data.get('job_id', '')
    with upgrade_job_lock(job_id):
        job = load_upgrade_job(job_id)
    if not job.get('complete') and job.get('ready', True):
        # Status remains observational, but it may replace a worker that died
        # after a service/process restart. The lifetime flock rejects duplicate
        # workers when the original is merely busy in a long device check.
        heartbeat = max(
            int(job.get('worker_heartbeat', 0) or 0),
            int(job.get('worker_started_at', 0) or 0),
        )
        if time.time() - heartbeat > 45:
            with upgrade_coordinator_lock():
                job = recover_provision_worker(job_id, upgrade=True)
    result_json({'success': True, 'job': job,
                 **({'reserved': reserved_upgrade_devices()} if job.get('complete') else {})})

def action_upgrade_active():
    """Include terminal jobs that still need their ONIE rollback."""
    with upgrade_coordinator_lock():
        try:
            jobs = list_upgrade_jobs(strict=True)
        except RuntimeError as exc:
            error_json(str(exc))
        candidates = [job for job in jobs if upgrade_job_is_open(job)]
        reserved = reserved_upgrade_devices(jobs)
        if not candidates:
            result_json({'success': True, 'job': None, 'reserved': reserved})
        job = max(candidates, key=lambda item: int(item.get('created_at', 0)))
        # Coordinator serialization prevents recovery from observing a job in
        # the middle of its alias/artifact initialization transaction.
        if not job.get('complete') and job.get('ready', True):
            job = recover_provision_worker(job['id'], upgrade=True)
    result_json({'success': True, 'job': job, 'reserved': reserved})


def action_upgrade_release():
    """An administrator has checked a switch whose upgrade result is not known."""
    try:
        data = json.loads(POST_DATA)
        job_id, ip = data['job_id'], str(data['ip'])
    except (KeyError, TypeError, ValueError):
        error_json('job_id and ip are required')
    with upgrade_coordinator_lock():
        with upgrade_job_lock(job_id):
            job = load_upgrade_job(job_id)
            for item in uncertain_upgrade_devices(job):
                if item['ip'] == ip:
                    item['released_at'] = int(time.time())
                    save_upgrade_job(job)
        # Repeating a release is harmless: the switch is simply not listed.
        reserved = reserved_upgrade_devices()
    result_json({'success': True, 'reserved': reserved})


def resume_upgrade_workers():
    """Restart interrupted persisted workers without waiting for a browser."""
    try:
        with upgrade_coordinator_lock():
            jobs = list_upgrade_jobs(strict=True)
            gc_upgrade_ztp_artifacts(jobs)
    except Exception as exc:
        print(f'ZTP artifact cleanup warning: {exc}', file=sys.stderr)
        return
    for job in [item for item in jobs if not item.get('complete')]:
        if job.get('ready', True) is False:
            if time.time() - float(job.get('created_at', time.time())) <= 120:
                continue
            alias_snapshot = None
            try:
                with upgrade_coordinator_lock():
                    with upgrade_job_lock(job['id']):
                        current = load_upgrade_job(job['id'])
                    if current.get('complete'):
                        continue
                    if current.get('ready', True):
                        job = current
                    else:
                        alias_snapshot = deserialize_onie_alias_snapshot(
                            current.get('onie_alias_snapshot')
                        )
                        verify_upgrade_job_image(current)
                        verify_upgrade_job_ztp(current)
                        verify_onie_alias_ownership(current)
                        if len(ensure_onie_symlinks(current.get('image_name', ''))) != \
                                len(ONIE_ALIAS_NAMES):
                            raise RuntimeError('Could not recover ONIE aliases')
                        with upgrade_job_lock(job['id']):
                            current = load_upgrade_job(job['id'])
                            if current.get('complete') or current.get('cancelled'):
                                raise RuntimeError('Upgrade was cancelled during recovery')
                            current['aliases_published'] = True
                            current['ready'] = True
                            # The claim is ready but there is no live worker.
                            current['worker_heartbeat'] = current['created_at']
                            current.pop('worker_error', None)
                            save_upgrade_job(current)
                        job = current
            except Exception as exc:
                try:
                    with upgrade_coordinator_lock(), upgrade_job_lock(job['id']):
                        current = load_upgrade_job(job['id'])
                        if current.get('complete') or current.get('ready'):
                            continue
                        if alias_snapshot is not None:
                            try:
                                verify_onie_alias_ownership(current)
                                if not restore_onie_aliases(alias_snapshot):
                                    current['alias_rollback_failed'] = True
                            except (OSError, RuntimeError):
                                current['alias_rollback_failed'] = True
                        for item in current.get('devices', []):
                            if item.get('status') in ('queued', 'starting') and \
                                    not item.get('launch_attempted_at'):
                                item['status'] = 'blocked'
                        current['worker_error'] = (
                            'Upgrade initialization recovery failed: ' +
                            str(exc)[:200]
                        )
                        finalize_upgrade_job(current)
                        save_upgrade_job(current)
                except Exception:
                    pass
                continue
        heartbeat = max(int(job.get('worker_heartbeat', 0) or 0),
                        int(job.get('worker_started_at', 0) or 0))
        if time.time() - heartbeat <= 45:
            continue
        with upgrade_coordinator_lock():
            recover_provision_worker(job['id'], upgrade=True)

def action_upgrade_cancel():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    job_id = data.get('job_id', '')
    with upgrade_coordinator_lock():
        with upgrade_job_lock(job_id):
            job = load_upgrade_job(job_id)
        # A terminal job no longer owns the aliases. A delayed or repeated
        # cancel must not undo the next job's publication.
        if job.get('complete') and not job.get('alias_rollback_failed'):
            result_json({'success': True, 'job': job})
        if job.get('ready', True) is False or job.get('alias_rollback_failed'):
            try:
                if any(other['id'] != job_id and upgrade_job_is_open(other)
                       for other in list_upgrade_jobs(strict=True)):
                    raise RuntimeError('Another upgrade owns the ONIE aliases')
                snapshot = deserialize_onie_alias_snapshot(
                    job.get('onie_alias_snapshot')
                )
                verify_onie_alias_ownership(job)
                if not restore_onie_aliases(snapshot):
                    raise RuntimeError('ONIE alias rollback was incomplete')
            except Exception as exc:
                error_json('Could not safely cancel initializing upgrade: ' + str(exc))
        with upgrade_job_lock(job_id):
            job = load_upgrade_job(job_id)
            job.pop('alias_rollback_failed', None)
            job['cancelled'] = True
            for item in job['devices']:
                if item['status'] == 'queued' or (
                    item['status'] == 'starting' and
                    not item.get('launch_attempted_at')
                ):
                    item['status'] = 'cancelled'
                    item.pop('operation_id', None)
                    item.pop('message', None)
            finalize_upgrade_job(job)
            save_upgrade_job(job)
    result_json({'success': True, 'job': job})

# ======================== SSH KEY ========================

DEFAULT_CONFIG_LOCK_FILE = '/etc/nfa.conf.lock'
DEFAULT_SSH_KEY_LOCK_FILE = '/var/lib/nfa/ssh-key.lock'
CONFIG_LOCK_FILE = os.environ.get(
    'NFA_CONFIG_LOCK_FILE', DEFAULT_CONFIG_LOCK_FILE
)
SSH_KEY_LOCK_FILE = os.environ.get(
    'NFA_SSH_KEY_LOCK_FILE', DEFAULT_SSH_KEY_LOCK_FILE
)


@contextmanager
def _exclusive_regular_lock(path, production_path):
    """Lock one pre-seeded regular file without following a symlink."""
    try:
        metadata = os.lstat(path)
    except OSError as exc:
        raise RuntimeError(
            f'Required transaction lock is unavailable: {path}'
        ) from exc
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & stat.S_IWOTH:
        raise RuntimeError(
            f'Transaction lock has unsafe type or permissions: {path}'
        )
    if (os.path.abspath(path) == production_path
            and metadata.st_uid != 0):
        raise RuntimeError(
            f'Production transaction lock is not root-owned: {path}'
        )

    flags = os.O_RDWR | getattr(os, 'O_CLOEXEC', 0)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    descriptor = None
    locked = False
    try:
        descriptor = os.open(path, flags)
        opened = os.fstat(descriptor)
        if ((opened.st_dev, opened.st_ino) !=
                (metadata.st_dev, metadata.st_ino)
                or not stat.S_ISREG(opened.st_mode)):
            os.close(descriptor)
            descriptor = None
            raise RuntimeError(f'Transaction lock changed while opening: {path}')
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        locked = True
    except OSError as exc:
        if descriptor is not None:
            os.close(descriptor)
            descriptor = None
        raise RuntimeError(f'Could not acquire transaction lock: {path}') from exc
    try:
        yield
    finally:
        if descriptor is not None:
            try:
                if locked:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)


def _run_key_command(command, *, input_text=None, timeout=15):
    """Run one key-management command and turn every failure into an error."""
    try:
        result = subprocess.run(
            command, input=input_text, capture_output=True, text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('SSH key operation timed out') from exc
    except OSError as exc:
        raise RuntimeError(f'Could not run SSH key operation: {exc}') from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()[:240]
        raise RuntimeError(detail or f'SSH key operation failed ({result.returncode})')
    return result


def _as_collector(command, *, input_text=None, timeout=15):
    """Run a checked argv command as the configured collector account."""
    return _run_key_command(
        ['sudo', '-n', '-u', NFA_USER] + list(command),
        input_text=input_text, timeout=timeout,
    )


def _public_key_identity(value):
    """Return the algorithm/blob pair; comments are deliberately ignored."""
    parts = (value or '').strip().split()
    if len(parts) < 2:
        raise RuntimeError('Derived SSH public key is invalid')
    return tuple(parts[:2])


def _validate_private_key_content(private_key):
    """Validate an unencrypted private key before any installed key is touched."""
    if not isinstance(private_key, str) or not private_key.strip():
        raise RuntimeError('Invalid private key')
    if len(private_key.encode('utf-8')) > 256 * 1024:
        raise RuntimeError('Private key is too large')
    if '\x00' in private_key:
        raise RuntimeError('Private key contains NUL bytes')

    with tempfile.TemporaryDirectory(prefix='nfa-key-validate-') as temp_dir:
        candidate = os.path.join(temp_dir, 'candidate')
        with open(candidate, 'w', encoding='utf-8', newline='') as handle:
            handle.write(private_key)
            if not private_key.endswith('\n'):
                handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(candidate, 0o600)
        try:
            derived = _run_key_command(
                ['/usr/bin/ssh-keygen', '-y', '-P', '', '-f', candidate],
                timeout=10,
            ).stdout.strip()
        except RuntimeError as exc:
            raise RuntimeError(
                'Invalid or passphrase-protected private key; import an '
                'unencrypted OpenSSH key.'
            ) from exc

    algorithm = _public_key_identity(derived)[0]
    if algorithm == 'ssh-ed25519':
        return 'ed25519', 'id_ed25519', derived
    if algorithm == 'ssh-rsa':
        return 'rsa', 'id_rsa', derived
    raise RuntimeError(f'Unsupported SSH private key type: {algorithm}')


def _cleanup_collector_key_paths(paths):
    if not paths:
        return
    try:
        _as_collector(['/usr/bin/rm', '-f', '--'] + list(paths), timeout=10)
    except RuntimeError:
        pass


def _keep_replaced_key_pairs(pairs):
    """Keep replaced pairs as id_rsa.before-new-key. Returns the names of the private files.

    On a native server the account of NFA is often that of a person, whose key may
    open other doors, and the old key is the way back into every switch. SSH does not
    try it under that name. Nothing is replaced: the next pair gets a number, and one
    that is there already is not kept twice.
    """
    script = r'''
set -u
umask 077
while [ "$#" -ge 2 ]; do
    backup=$1 path=$2
    shift 2
    [ -e "$backup" ] || [ -e "$backup.pub" ] || { rm -f -- "$backup" "$backup.pub"; continue; }
    number=1 kept="$path.before-new-key"
    while [ -e "$kept" ] || [ -L "$kept" ] || [ -e "$kept.pub" ] || [ -L "$kept.pub" ]; do
        if cmp -s -- "$backup" "$kept"; then
            rm -f -- "$backup" "$backup.pub"
            continue 2
        fi
        number=$((number + 1))
        kept="$path.before-new-key-$number"
    done
    if cmp -s -- "$backup" "$path"; then
        rm -f -- "$backup" "$backup.pub"
        continue
    fi
    for end in "" .pub; do
        [ ! -e "$backup$end" ] || mv -- "$backup$end" "$kept$end" || exit 1
    done
    printf '%s\n' "${kept##*/}"
done
'''
    arguments = [item for pair in pairs for item in pair]
    try:
        return _as_collector(['/bin/bash', '-c', script, 'nfa-key-keep', *arguments],
                             timeout=20).stdout.split()
    except RuntimeError as exc:
        # The new key works. The old one is still there, under a hidden name.
        print(f'Could not rename the replaced SSH key: {exc}', file=sys.stderr)
        return []


def _install_collector_key_pair(private_key, public_key, key_name, ssh_dir=None):
    """Activate one collector pair, retiring the other algorithm with rollback.

    Returns the public key and the names under which the replaced keys are kept.
    """
    if key_name not in ('id_ed25519', 'id_rsa'):
        raise RuntimeError('Unsupported collector key target')
    if _public_key_identity(public_key) != _public_key_identity(
            _validate_private_key_content(private_key)[2]):
        raise RuntimeError('SSH private/public key pair does not match')

    ssh_dir = ssh_dir or os.path.join(os.path.expanduser(f'~{NFA_USER}'), '.ssh')
    private_path = os.path.join(ssh_dir, key_name)
    public_path = private_path + '.pub'
    other_key_name = 'id_rsa' if key_name == 'id_ed25519' else 'id_ed25519'
    other_private_path = os.path.join(ssh_dir, other_key_name)
    other_public_path = other_private_path + '.pub'
    token = uuid.uuid4().hex
    staged_private = os.path.join(ssh_dir, f'.{key_name}.stage.{token}')
    staged_public = staged_private + '.pub'
    backup_private = os.path.join(ssh_dir, f'.{key_name}.backup.{token}')
    backup_public = backup_private + '.pub'
    backup_other_private = os.path.join(
        ssh_dir, f'.{other_key_name}.backup.{token}'
    )
    backup_other_public = backup_other_private + '.pub'
    activated = False

    activate_script = r'''
set -u
private_path=$1
public_path=$2
other_private_path=$3
other_public_path=$4
staged_private=$5
staged_public=$6
backup_private=$7
backup_public=$8
backup_other_private=$9
backup_other_public=${10}
target_started=0

restore_one() {
    backup=$1
    destination=$2
    if [ -e "$backup" ] || [ -L "$backup" ]; then
        rm -f -- "$destination" || rollback_failed=1
        mv -f -- "$backup" "$destination" || rollback_failed=1
    fi
}

rollback() {
    rollback_failed=0
    if [ "$target_started" -eq 1 ]; then
        rm -f -- "$private_path" "$public_path" || rollback_failed=1
    fi
    restore_one "$backup_private" "$private_path"
    restore_one "$backup_public" "$public_path"
    restore_one "$backup_other_private" "$other_private_path"
    restore_one "$backup_other_public" "$other_public_path"
    rm -f -- "$staged_private" "$staged_public" || rollback_failed=1
    return "$rollback_failed"
}

if [ -e "$backup_private" ] || [ -L "$backup_private" ] || \
   [ -e "$backup_public" ] || [ -L "$backup_public" ] || \
   [ -e "$backup_other_private" ] || [ -L "$backup_other_private" ] || \
   [ -e "$backup_other_public" ] || [ -L "$backup_other_public" ]; then
    exit 90
fi
if [ -e "$private_path" ] || [ -L "$private_path" ]; then
    if ! mv -- "$private_path" "$backup_private"; then rollback; exit 91; fi
fi
if [ -e "$public_path" ] || [ -L "$public_path" ]; then
    if ! mv -- "$public_path" "$backup_public"; then rollback; exit 92; fi
fi
if [ -e "$other_private_path" ] || [ -L "$other_private_path" ]; then
    if ! mv -- "$other_private_path" "$backup_other_private"; then rollback; exit 93; fi
fi
if [ -e "$other_public_path" ] || [ -L "$other_public_path" ]; then
    if ! mv -- "$other_public_path" "$backup_other_public"; then rollback; exit 94; fi
fi
if ! mv -- "$staged_private" "$private_path"; then rollback; exit 95; fi
target_started=1
if ! mv -- "$staged_public" "$public_path"; then rollback; exit 96; fi
if ! chmod 600 "$private_path" || ! chmod 644 "$public_path"; then rollback; exit 97; fi
'''
    rollback_script = r'''
set -u
private_path=$1
public_path=$2
other_private_path=$3
other_public_path=$4
backup_private=$5
backup_public=$6
backup_other_private=$7
backup_other_public=$8
staged_private=$9
staged_public=${10}
rollback_failed=0
rm -f -- "$private_path" "$public_path" "$staged_private" "$staged_public" || rollback_failed=1
restore_one() {
    backup=$1
    destination=$2
    if [ -e "$backup" ] || [ -L "$backup" ]; then
        rm -f -- "$destination" || rollback_failed=1
        mv -f -- "$backup" "$destination" || rollback_failed=1
    fi
}
restore_one "$backup_private" "$private_path"
restore_one "$backup_public" "$public_path"
restore_one "$backup_other_private" "$other_private_path"
restore_one "$backup_other_public" "$other_public_path"
exit "$rollback_failed"
'''

    # Backup/restore owns the global configuration lock while replacing the
    # whole config + SSH-key bundle. Always acquire in global -> key order so a
    # Setup key action can neither race that restore nor deadlock with it.
    with _exclusive_regular_lock(
            CONFIG_LOCK_FILE, DEFAULT_CONFIG_LOCK_FILE), \
         _exclusive_regular_lock(
            SSH_KEY_LOCK_FILE, DEFAULT_SSH_KEY_LOCK_FILE):
        try:
            _as_collector([
                '/bin/bash', '-c',
                'umask 077; mkdir -p -- "$1" && chmod 700 "$1"',
                'nfa-key-dir', ssh_dir,
            ])
            _as_collector(['/usr/bin/tee', staged_private], input_text=private_key)
            _as_collector(['/usr/bin/tee', staged_public], input_text=public_key)
            _as_collector([
                '/bin/bash', '-c',
                'chmod 600 "$1" && chmod 644 "$2"; '
                'sync -f "$1" "$2" 2>/dev/null || true',
                'nfa-key-stage', staged_private, staged_public,
            ])

            staged_derived = _as_collector([
                '/usr/bin/ssh-keygen', '-y', '-P', '', '-f', staged_private,
            ], timeout=10).stdout.strip()
            if _public_key_identity(staged_derived) != _public_key_identity(public_key):
                raise RuntimeError('Staged SSH private/public key pair does not match')

            _as_collector([
                '/bin/bash', '-c', activate_script, 'nfa-key-activate',
                private_path, public_path, other_private_path, other_public_path,
                staged_private, staged_public, backup_private, backup_public,
                backup_other_private, backup_other_public,
            ], timeout=20)
            activated = True

            installed_derived = _as_collector([
                '/usr/bin/ssh-keygen', '-y', '-P', '', '-f', private_path,
            ], timeout=10).stdout.strip()
            installed_public = _as_collector(
                ['/usr/bin/cat', public_path], timeout=5,
            ).stdout.strip()
            if (_public_key_identity(installed_derived) != _public_key_identity(public_key)
                    or _public_key_identity(installed_public) != _public_key_identity(public_key)):
                raise RuntimeError('Installed SSH key pair failed verification')

            return installed_public, _keep_replaced_key_pairs((
                (backup_private, private_path), (backup_other_private, other_private_path)))
        except Exception:
            if activated:
                try:
                    _as_collector([
                        '/bin/bash', '-c', rollback_script, 'nfa-key-rollback',
                        private_path, public_path, other_private_path,
                        other_public_path, backup_private, backup_public,
                        backup_other_private, backup_other_public,
                        staged_private, staged_public,
                    ], timeout=20)
                except RuntimeError as rollback_error:
                    raise RuntimeError(
                        'SSH key installation failed and rollback was incomplete: '
                        + str(rollback_error)
                    )
            else:
                # The activation script restores backups on ordinary failure.
                # Never delete backup paths here: if that rollback itself was
                # interrupted, they are the last copy of the old working key.
                _cleanup_collector_key_paths((staged_private, staged_public))
            raise


def get_ssh_key_info():
    """Return only an installed, readable and matching collector key pair."""
    home = os.path.expanduser(f'~{NFA_USER}')
    for key_type, key_name in [('ed25519', 'id_ed25519'), ('rsa', 'id_rsa')]:
        private_path = os.path.join(home, '.ssh', key_name)
        pub_path = os.path.join(home, '.ssh', f'{key_name}.pub')
        try:
            derived = _as_collector([
                '/usr/bin/ssh-keygen', '-y', '-P', '', '-f', private_path,
            ], timeout=10).stdout.strip()
            public = _as_collector(['/usr/bin/cat', pub_path], timeout=5).stdout.strip()
            if _public_key_identity(derived) == _public_key_identity(public):
                return public, key_type, pub_path
        except RuntimeError:
            continue
    return None, None, None

def collector_key_state():
    """'present', 'absent' or 'unknown' for the collector private key files.

    get_ssh_key_info() returns nothing for a key it cannot read, a key with a
    passphrase or a pair that does not match. That is still the key the
    devices trust, so it must not be mistaken for "no key yet".
    """
    ssh_dir = os.path.join(os.path.expanduser(f'~{NFA_USER}'), '.ssh')
    script = ('for path in "$@"; do if [ -e "$path" ] || [ -L "$path" ]; then '
              'echo present; exit 0; fi; done; echo absent')
    try:
        answer = _as_collector([
            '/usr/bin/bash', '-c', script, 'nfa-key-state',
            os.path.join(ssh_dir, 'id_ed25519'), os.path.join(ssh_dir, 'id_rsa'),
        ], timeout=5).stdout.strip()
    except RuntimeError:
        return 'unknown'
    return answer if answer in ('present', 'absent') else 'unknown'


def key_replacement_refusal(data, state):
    """The error for overwriting a collector key without saying so, or None."""
    if isinstance(data, dict) and data.get('replace') is True:
        return None
    if state == 'absent':
        return None
    if state == 'present':
        return ('A collector SSH key already exists. Replacing it locks NFA out '
                'of every device that trusts the current key until the new one '
                'is distributed. Confirm the replacement to continue.')
    return ('Could not check whether a collector SSH key already exists. '
            'Confirm the replacement to continue.')


def refuse_unconfirmed_key_replacement(data):
    refusal = key_replacement_refusal(data, collector_key_state())
    if refusal:
        result_json({"success": False, "code": "key_exists", "error": refusal})


def action_get_ssh_key():
    pub_key, key_type, key_file = get_ssh_key_info()
    if pub_key:
        result_json({"success": True, "public_key": pub_key, "key_type": key_type,
                     "key_file": key_file, "key_state": "present"})
    else:
        result_json({"success": True, "public_key": "", "key_type": "", "key_file": "",
                     "key_state": collector_key_state()})

def action_generate_ssh_key():
    try:
        data = json.loads(POST_DATA or '{}')
    except Exception:
        data = {}
    refuse_unconfirmed_key_replacement(data)
    try:
        with tempfile.TemporaryDirectory(prefix='nfa-keygen-') as temp_dir:
            candidate = os.path.join(temp_dir, 'id_ed25519')
            _run_key_command([
                '/usr/bin/ssh-keygen', '-q', '-t', 'ed25519', '-N', '',
                '-f', candidate, '-C', 'nfa@provision',
            ], timeout=15)
            with open(candidate, encoding='utf-8') as handle:
                private_key = handle.read()
            with open(candidate + '.pub', encoding='utf-8') as handle:
                generated_public = handle.read().strip()

        key_type, key_name, derived = _validate_private_key_content(private_key)
        if _public_key_identity(generated_public) != _public_key_identity(derived):
            raise RuntimeError('Generated SSH key pair failed validation')
        public_key = derived + f' {NFA_USER}@provision\n'
        installed_public, kept = _install_collector_key_pair(
            private_key, public_key, key_name,
        )
        pub_path = os.path.join(
            os.path.expanduser(f'~{NFA_USER}'), '.ssh', key_name + '.pub'
        )
        result_json({"success": True, "public_key": installed_public,
                     "key_type": key_type, "key_file": pub_path, "kept": kept})
    except Exception as e:
        error_json(str(e))

def action_import_ssh_key():
    """Import an existing private key (paste from another server/setup).
    All file operations run as NFA_USER via sudo to ensure correct ownership.
    """
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    if not isinstance(data, dict):
        error_json("Invalid JSON data")

    private_key = data.get('private_key', '')
    if not isinstance(private_key, str):
        error_json("Invalid private key")
    # ssh-keygen refuses a key file with the line ends of Windows.
    private_key = private_key.replace('\r\n', '\n')
    if not private_key.endswith('\n'):
        private_key += '\n'

    try:
        key_type, key_name, derived = _validate_private_key_content(private_key)
    except Exception as e:
        error_json(str(e))
    refuse_unconfirmed_key_replacement(data)

    try:
        public_key = derived + f' {NFA_USER}@imported\n'
        installed_public, kept = _install_collector_key_pair(
            private_key, public_key, key_name,
        )
        pub_path = os.path.join(
            os.path.expanduser(f'~{NFA_USER}'), '.ssh', key_name + '.pub'
        )
        result_json({"success": True, "public_key": installed_public,
                     "key_type": key_type, "key_file": pub_path, "kept": kept})
    except Exception as e:
        error_json(str(e))

# ======================== OS IMAGES ========================

def ztp_image_listing(content):
    images = list_os_image_objects()
    if reconcile_provision_root_links(images):
        images = list_os_image_objects()
    # Older uploads accepted hidden and ONIE-reserved names. Keep these
    # visible for deletion without selecting or republishing an image.
    if os.path.isdir(PROVISION_UPLOAD_DIR):
        for name in sorted(os.listdir(PROVISION_UPLOAD_DIR)):
            path = os.path.join(PROVISION_UPLOAD_DIR, name)
            if (name.startswith(('.', 'onie-installer')) and valid_os_image_name(name)
                    and os.path.isfile(path) and not os.path.islink(path)):
                images.append({'name': name, 'size_bytes': os.path.getsize(path),
                               'cleanup_only': True, 'served': False})
    target = ztp_script_static_setting(content, 'CUMULUS_TARGET_RELEASE')
    image = ztp_script_static_setting(content, 'CUMULUS_IMAGE_NAME')
    if not image and target:
        image = f'cumulus-linux-{target}-mlx-amd64.bin'
    return {"success": True, "images": images, "target": target, "active_image": image}


def action_list_os_images():
    """List uploaded images and identify the one named by the saved script."""
    try:
        with open(ZTP_SCRIPT_FILE, encoding='utf-8') as script:
            content = script.read()
    except (OSError, UnicodeError):
        content = ''
    result_json(ztp_image_listing(content))


def multipart_boundary_bytes(content_type):
    """Return the RFC multipart delimiter bytes from a Content-Type value."""
    match = re.search(
        r'(?:^|;)\s*boundary\s*=\s*(?:"([^"]+)"|([^;\s]+))',
        content_type or '', re.IGNORECASE,
    )
    boundary = (match.group(1) or match.group(2)) if match else ''
    if not boundary or len(boundary) > 200 or '\r' in boundary or '\n' in boundary:
        raise ValueError('Missing or invalid multipart boundary')
    try:
        return b'--' + boundary.encode('ascii')
    except UnicodeEncodeError as exc:
        raise ValueError('Multipart boundary must be ASCII') from exc


def multipart_file_part(upload_path, boundary_bytes, header_limit=65536):
    """Locate a single browser-uploaded file part without reading its body."""
    total_size = os.path.getsize(upload_path)
    with open(upload_path, 'rb') as upload:
        head = upload.read(min(total_size, header_limit + 1))

    # Browsers place the opening delimiter at byte zero.  Retain support for a
    # standards-compliant preamble, but only accept a delimiter at line start.
    opening = boundary_bytes + b'\r\n'
    if head.startswith(opening):
        boundary_pos = 0
    else:
        preamble_marker = b'\r\n' + opening
        preamble_pos = head.find(preamble_marker)
        boundary_pos = preamble_pos + 2 if preamble_pos >= 0 else -1
    if boundary_pos < 0:
        raise ValueError('No file found in upload (bad boundary)')

    header_start = boundary_pos + len(opening)
    header_end = head.find(b'\r\n\r\n', header_start)
    if header_end < 0 or header_end > header_limit:
        raise ValueError('Malformed multipart upload headers')
    headers = head[header_start:header_end]
    filename_match = re.search(rb'filename="([^"]+)"', headers, re.IGNORECASE)
    if not filename_match:
        raise ValueError('No filename in upload')
    filename = os.path.basename(filename_match.group(1).decode('latin-1'))
    body_start = header_end + 4

    # The file ends immediately before the CRLF which introduces the real
    # closing delimiter.  Validate it at EOF instead of estimating its size or
    # searching/trimming arbitrary bytes from the binary payload.
    closing = b'\r\n' + boundary_bytes + b'--'
    closing_pos = -1
    with open(upload_path, 'rb') as upload:
        for trailer in (closing + b'\r\n', closing):
            if total_size < len(trailer):
                continue
            candidate = total_size - len(trailer)
            upload.seek(candidate)
            if upload.read(len(trailer)) == trailer:
                closing_pos = candidate
                break
    if closing_pos < body_start:
        raise ValueError('Malformed multipart upload (closing boundary missing)')
    return filename, body_start, closing_pos


def remove_upload_temp(path):
    if not path:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def action_upload_os_image():
    """Handle multipart file upload for OS images.
    Streams the preserved CGI body to disk and publishes the extracted image
    with an atomic replacement, without loading the image into memory.
    """
    content_type = os.environ.get('CONTENT_TYPE', '')
    if not re.match(r'^\s*multipart/form-data(?:\s*;|\s*$)', content_type, re.IGNORECASE):
        error_json("Expected multipart/form-data upload")

    try:
        boundary_bytes = multipart_boundary_bytes(content_type)
        content_length = int(os.environ.get('CONTENT_LENGTH', '0'))
    except (TypeError, ValueError) as exc:
        error_json(str(exc))
    if content_length <= 0:
        error_json("No file data received (CONTENT_LENGTH=0)")

    tmp_upload_path = None
    body_temp_path = None
    stage = None
    file_size = 0

    def extract_image(destination):
        with open(tmp_upload_path, 'rb') as src, destination as dst:
            src.seek(body_start)
            written = 0
            while written < file_size:
                chunk = src.read(min(65536, file_size - written))
                if not chunk:
                    raise ValueError(
                        f'Incomplete image extraction ({written}/{file_size} bytes)'
                    )
                dst.write(chunk)
                written += len(chunk)
            dst.flush()
            os.fsync(dst.fileno())

    try:
        upload_fd = int(os.environ.get('PROVISION_UPLOAD_FD', '-1'))
        if upload_fd < 0:
            raise RuntimeError('Upload request body is unavailable')
        upload_stream = os.fdopen(upload_fd, 'rb', closefd=False)

        # Beside its destination: on Ubuntu 26.04 /tmp is memory, half of it at most.
        beside = PROVISION_UPLOAD_DIR if os.access(PROVISION_UPLOAD_DIR, os.R_OK | os.W_OK | os.X_OK) else None
        for name in os.listdir(beside) if beside else ():
            # What a restart of the server left behind of an earlier upload
            try:
                if re.fullmatch(r'\..*\.upload(?:-\d+-[0-9a-f]{32})?', name) and \
                        time.time() - os.lstat(os.path.join(beside, name)).st_mtime > 86400:
                    remove_upload_temp(os.path.join(beside, name))
            except FileNotFoundError:
                pass                # another upload has just ended
        with tempfile.NamedTemporaryFile(delete=False, dir=beside, prefix='.', suffix='.upload') as tmp_upload:
            tmp_upload_path = tmp_upload.name
            remaining = content_length
            while remaining:
                chunk = upload_stream.read(min(65536, remaining))
                if not chunk:
                    raise ValueError(
                        f'Incomplete upload body ({content_length - remaining}/{content_length} bytes)'
                    )
                tmp_upload.write(chunk)
                remaining -= len(chunk)
            tmp_upload.flush()
            os.fsync(tmp_upload.fileno())

        filename, body_start, body_end = multipart_file_part(
            tmp_upload_path, boundary_bytes
        )
        if not valid_os_image_name(filename):
            raise ValueError(
                f"Invalid file type: {filename}. Only .bin, .img, .iso allowed."
            )
        if filename.startswith(('.', 'onie-installer')):
            raise ValueError('Hidden and ONIE fallback filenames are reserved. Rename the image.')
        file_size = body_end - body_start
        if file_size <= 0:
            raise ValueError('Cannot upload an empty OS image')
        dest = os.path.join(PROVISION_UPLOAD_DIR, filename)

        os.makedirs(PROVISION_UPLOAD_DIR, mode=0o775, exist_ok=True)
        stage = os.path.join(
            PROVISION_UPLOAD_DIR, f'.{filename}.upload-{os.getpid()}-{uuid.uuid4().hex}'
        )
        extract_image(open(stage, 'xb'))
        if os.path.getsize(stage) != file_size:
            raise RuntimeError('staged image size mismatch')
        os.chmod(stage, 0o664)
        final_size = publish_uploaded_image(stage, dest, filename, file_size)
        stage = None
        refresh_ztp_image_binding()
        result_json({"success": True, "message": f"Uploaded {filename}", "size": final_size})
    except PermissionError:
        # Repair legacy upload-directory ownership, then retain the same staged
        # atomic publish semantics.  Never copy directly over an existing image.
        remove_upload_temp(stage)
        stage = None
        if file_size <= 0:
            error_json("Write failed before the uploaded image body could be extracted")
        try:
            body_fd, body_temp_path = tempfile.mkstemp(suffix='.' + filename)
            extract_image(os.fdopen(body_fd, 'wb'))
        except Exception as exc:
            error_json(f"Write failed: {exc}")
        mkdir_result = subprocess.run(
            ['sudo', 'mkdir', '-p', PROVISION_UPLOAD_DIR], capture_output=True, timeout=10
        )
        dir_chown_result = subprocess.run(
            ['sudo', 'chown', f'{NFA_USER}:www-data', PROVISION_UPLOAD_DIR],
            capture_output=True, timeout=5,
        ) if mkdir_result.returncode == 0 else mkdir_result
        dir_chmod_result = subprocess.run(
            ['sudo', 'chmod', '775', PROVISION_UPLOAD_DIR], capture_output=True, timeout=5
        ) if dir_chown_result.returncode == 0 else dir_chown_result
        if dir_chmod_result.returncode != 0:
            error_json("Write failed: permission denied")

        stage = os.path.join(
            PROVISION_UPLOAD_DIR, f'.{filename}.upload-{os.getpid()}-{uuid.uuid4().hex}'
        )
        copy_result = subprocess.run(
            ['sudo', 'cp', body_temp_path, stage], capture_output=True, timeout=300
        )
        chown_result = subprocess.run(
            ['sudo', 'chown', f'{NFA_USER}:www-data', stage], capture_output=True, timeout=5
        ) if copy_result.returncode == 0 else copy_result
        chmod_result = subprocess.run(
            ['sudo', 'chmod', '664', stage], capture_output=True, timeout=5
        ) if chown_result.returncode == 0 else chown_result
        if chmod_result.returncode != 0:
            error_json("Write failed: permission denied")
        try:
            with open(stage, 'rb') as staged:
                os.fsync(staged.fileno())
            if os.path.getsize(stage) != file_size:
                raise RuntimeError('staged image size mismatch')
            final_size = publish_uploaded_image(stage, dest, filename, file_size)
            stage = None
        except Exception as exc:
            error_json(f"Write failed: {exc}")
        refresh_ztp_image_binding()
        result_json({"success": True, "message": f"Uploaded {filename} (via sudo)",
                     "size": final_size})
    except Exception as e:
        error_json(f"Upload failed: {e}")
    finally:
        remove_upload_temp(stage)
        remove_upload_temp(tmp_upload_path)
        remove_upload_temp(body_temp_path)

def action_delete_os_image():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    
    name = data.get('name', '')
    if not valid_os_image_name(name):
        error_json("Invalid filename")

    with upgrade_coordinator_lock():
        filepath = resolve_os_image_path(name)
        if not filepath:
            error_json(f"File not found: {name}")

        try:
            used = image_in_use_error(name)
        except RuntimeError as exc:
            error_json(str(exc))
        if used:
            error_json(used + ' The image cannot be deleted.')
        if provision_root_link_state(name) == 'foreign':
            error_json('The web-root file conflicts with this upload. Resolve the conflict before deleting.')

        # Check each spelling independently, before changing either the ZTP
        # binding or the image. A foreign file may have replaced just one URL.
        cleanup = {}
        for alias in ONIE_ALIAS_NAMES:
            stored = os.path.join(PROVISION_UPLOAD_DIR, alias)
            web = os.path.join(WEB_ROOT, alias)
            if os.path.islink(stored) and os.readlink(stored) == name:
                cleanup[stored] = name
                expected = os.path.relpath(stored, WEB_ROOT)
                if os.path.lexists(web) and (
                        not os.path.islink(web) or os.readlink(web) not in (expected, name)):
                    error_json(f'ONIE alias {alias} has changed. Resolve the conflict before deleting.')
                if os.path.islink(web):
                    cleanup[web] = os.readlink(web)
            elif os.path.islink(web) and os.readlink(web) == name:
                cleanup[web] = name

        def remove_path(path):
            if not os.path.lexists(path):
                return True
            try:
                os.remove(path)
                return True
            except PermissionError:
                result = subprocess.run(
                    ['sudo', 'rm', '-f', path], capture_output=True, timeout=5
                )
                return result.returncode == 0 and not os.path.lexists(path)

        try:
            previous = ztp_script_snapshot()
            unbound = unbind_ztp_image_name(name)
        except Exception as exc:
            error_json(f'Image retained. Could not clear ZTP binding: {exc}')
        try:
            if not remove_path(filepath):
                raise OSError(f'Could not delete {name}')
        except Exception as exc:
            if unbound:
                try:
                    write_managed_text(ZTP_SCRIPT_FILE, previous['content'], 0o775)
                except Exception as restore:
                    error_json(f'Deletion failed and ZTP binding could not be restored: {restore}')
            error_json(str(exc))
        root_link = os.path.join(WEB_ROOT, name)
        if os.path.abspath(filepath) != os.path.abspath(root_link) and not remove_path(root_link):
            error_json(f"Image deleted but web link could not be removed: {name}")

        for path, target in cleanup.items():
            if not os.path.islink(path) or os.readlink(path) != target or not remove_path(path):
                error_json(f'Image deleted. Review ONIE alias {os.path.basename(path)}.')

        payload = {"success": True, "message": f"Deleted {name}"}
        if unbound:
            payload["ztp_note"] = (
                'ZTP script was bound to the deleted image; reset to the '
                'release-derived default filename'
            )
        result_json(payload)

# ======================== SERIAL MAPPING ========================

def read_serial_mapping():
    """The revision and every displayed row come from the same open file."""
    try:
        with open(SERIAL_MAPPING_FILE, 'rb') as handle:
            raw = handle.read()
    except FileNotFoundError:
        raw = b''
    mappings = []
    commented = []
    for number, line in enumerate(raw.decode('utf-8').splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split()
        if len(parts) > 2 and parts[2].startswith('#'):
            # The row is clear, but the ZTP script refuses the file over it.
            # Load it, so that a save can write the file without the comment.
            commented.append(number)
            parts = parts[:2]
        if len(parts) != 2:
            raise ValueError(f'Invalid serial mapping on line {number}')
        mappings.append({'serial': parts[0], 'hostname': parts[1]})
    return {'success': True, 'mappings': mappings, 'commented_lines': commented,
            'revision': hashlib.sha256(raw).hexdigest()}


def check_serial_inventory(mappings, inventory):
    """Under the inventory lock, verify both directions before either file changes."""
    known = [r for r in inventory if r['serial'] and not r.get('commented')]
    by_serial = {r['serial'].casefold(): r for r in known}
    by_host = {r['hostname'].rstrip('.').casefold(): r for r in known}
    for row in mappings:
        key = row['hostname'].rstrip('.').casefold()
        serial = row['serial'].casefold()
        expected = by_serial.get(serial) or by_host.get(key)
        if expected and (expected['serial'].casefold() != serial
                         or expected['hostname'].rstrip('.').casefold() != key):
            result_json({
                'success': False, 'error_code': 'identity_conflict',
                'error': (f"ZTP mapping {row['serial']} → {row['hostname']} conflicts with Inventory "
                          f"({expected['serial']} → {expected['hostname']}). "
                          "Remove the conflicting ZTP mapping before reassigning the switch."),
            })


def serial_mapping_result():
    try:
        return read_serial_mapping()
    except (OSError, ValueError) as exc:
        return {'success': False, 'error': str(exc)}


def action_get_serial_mapping():
    result_json(dict(serial_mapping_result(), file=SERIAL_MAPPING_FILE))


def action_save_serial_mapping():
    """Save serial-mapping.txt from structured data."""
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")

    if not isinstance(data, dict) or 'mappings' not in data:
        result_json({
            'success': False, 'error_code': 'invalid_mapping',
            'error': 'Serial mapping was not saved: mappings must be provided',
        })
    try:
        mappings = normalize_serial_mappings(data['mappings'])
    except ValueError as exc:
        result_json({
            'success': False, 'error_code': 'invalid_mapping',
            'error': f'Serial mapping was not saved: {exc}',
        })
    with upgrade_coordinator_lock(), inventory_shared_lock():
        reject_provision_source_change_during_upgrade()
        try:
            if ('inventory_revision' in data
                    and data['inventory_revision'] != inventory_revision()):
                result_json({
                    'success': False, 'error_code': 'revision_conflict',
                    'error': 'Inventory changed since Auto-fill. Reload inventory and mappings before saving.',
                })
            current = read_serial_mapping()
            if data.get('revision') != current['revision']:
                result_json({
                    'success': False, 'error_code': 'revision_conflict',
                    'error': 'Serial mapping changed or was not loaded. Reload and review before saving.',
                })
            def identity(row):
                return row['serial'], row['hostname'].rstrip('.').lower()
            before, after = ({identity(row) for row in rows}
                             for rows in (current['mappings'], mappings))
            reject_provision_source_change_during_upgrade(
                value for row in before ^ after for value in row)
            # The switch downloads an exact URL. Use the existing spelling
            # only when it uniquely identifies a file, regardless of case.
            index = generated_config_index()
            inventory = _load_canonical_inventory_bindings_unlocked(include_monitored=True)
            inventory_names = {r['hostname'].rstrip('.').lower(): r['hostname'] for r in inventory}
            # A row that was already in the file stays as it is when it does
            # not agree. It must not keep the other rows from being saved.
            check_serial_inventory([row for row in mappings if identity(row) not in before], inventory)
            lines = ["# Serial → Hostname mapping for ZTP config resolution",
                     "# Format: SERIAL_NUMBER  HOSTNAME", ""]
            for row in mappings:
                key = row['hostname'].rstrip('.').lower()
                matches = index.get(key, set())
                spelling = next(iter(matches)).rsplit('.', 1)[0] if matches else None
                problem = None
                if len(matches) > 1:
                    problem = f'Multiple generated configs for {key}. Keep one file.'
                elif spelling and key in inventory_names and spelling != inventory_names[key]:
                    problem = f'Rename the generated config to match {inventory_names[key]}.'
                if problem and identity(row) not in before:
                    result_json({'success': False, 'error_code': 'config_conflict', 'error': problem})
                if not problem:
                    row['hostname'] = spelling or inventory_names.get(key, row['hostname'])
                lines.append(f"{row['serial']}  {row['hostname']}")
            content = '\n'.join(lines) + '\n'
            write_managed_text(SERIAL_MAPPING_FILE, content, 0o664)
        except Exception as exc:
            result_json({
                'success': False, 'error_code': 'write_failed',
                'error': f'Serial mapping was not saved: {exc}',
            })

    result_json({
        "success": True,
        "message": f"Saved {len(mappings)} mapping(s)",
        "saved": len(mappings),
        "mappings": mappings,
        "revision": hashlib.sha256(content.encode('utf-8')).hexdigest(),
    })

# ======================== GENERATED CONFIGS ========================

def valid_generated_config_name(filename):
    return bool(re.fullmatch(
        r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}\.ya?ml', str(filename or '')
    ))

def generated_config_index(sources=()):
    """Group case and terminal-dot variants using the inventory name rules."""
    index = {}
    existing = os.listdir(GENERATED_CONFIGS_DIR) if os.path.isdir(GENERATED_CONFIGS_DIR) else []
    for name in set(existing).union(sources):
        if valid_generated_config_name(name):
            key = name.rsplit('.', 1)[0].lower().rstrip('.')
            index.setdefault(key, set()).add(name)
    return index


def generated_inventory_names():
    """The serving URL and Discover must agree on one exact spelling."""
    return {row['hostname'].rstrip('.').lower(): row['hostname']
            for row in _load_canonical_inventory_bindings_unlocked(include_monitored=True)}


def serial_mapping_names():
    return ({row['hostname'].rstrip('.').lower(): row['hostname']
             for row in read_serial_mapping()['mappings']}, generated_inventory_names())


def check_generated_config_name(name, index, mapped):
    key = name.rsplit('.', 1)[0].lower().rstrip('.')
    mapping, inventory = mapped
    for source, names in (('inventory', inventory), ('ZTP mapping', mapping)):
        if key in names and names[key] != name.rsplit('.', 1)[0]:
            raise ValueError(f'Config filename must match the {source} for {names[key]} exactly.')
    conflicts = index.get(key, set()) - {name}
    if conflicts:
        raise ValueError(f'Conflicting config names: {name} and {min(conflicts)}. '
                         'Use the existing filename and keep only one file per switch.')


def validate_generated_config(raw):
    """Validate the NVUE document before replacing any existing bytes, and return it."""
    import yaml
    if not raw or len(raw) > 16777216:
        raise ValueError('Config must be nonempty and no larger than 16 MiB')
    class UniqueKeysLoader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            seen = set()
            for key, _value in node.value:
                # Check explicit keys before PyYAML expands a merge. An
                # explicit override of an inherited value is valid YAML.
                if key.tag == 'tag:yaml.org,2002:merge':
                    value = ('merge',)
                else:
                    value = self.construct_object(key)
                if value in seen:
                    raise ValueError(f'Duplicate YAML key on line {key.start_mark.line + 1}')
                seen.add(value)
            return super().construct_mapping(node, deep)

    try:
        doc = yaml.load(raw.decode('utf-8'), Loader=UniqueKeysLoader)
    except (UnicodeError, yaml.YAMLError, RecursionError, TypeError) as exc:
        raise ValueError('Invalid generated YAML') from exc
    entries = doc if isinstance(doc, list) else [doc]
    if not all(isinstance(row, dict) for row in entries) or not any(
        isinstance(row.get('set'), (dict, list)) for row in entries
    ):
        raise ValueError('Expected an NVUE configuration with a set section')
    return doc


# That of cumulus in the configuration which NVUE starts with, 5.9 to 5.19. A switch saves it with
# its own one until somebody tells NVUE another password
FACTORY_PASSWORD_HASH = '$y$j9T$isY/MpDAcSdgMppnXeMtf0$Pml/AJYHmBADK0pgpYmi6pbv46jnndLBCym7QDoDYU1'


def config_accounts(document, account):
    """(the accounts that an NVUE configuration names, the settings of *account*, its keys)"""
    def below(value, *names):
        for name in names:
            value = value.get(name) if isinstance(value, dict) else None
        return value if isinstance(value, dict) else {}

    users = {}
    for part in document if isinstance(document, list) else [document]:
        users.update(below(part, 'set', 'system', 'aaa', 'user'))
    return users, below(users, account), [str(below(row).get('key'))
                                          for row in below(users, account, 'ssh', 'authorized-key').values()]


def config_login_loss(document, account, public_key):
    """What NVUE takes from the login of NFA with this configuration, as a list.

    Since Cumulus Linux 5.9 it deletes an account of its own that the configuration does not
    name ('account': it names none, 'other': only others), and writes the keys of an account
    from the configuration alone ('key'). Without a hash, or with the * that "nv config show"
    prints for it, the account is left without a password or locked, and with that of the
    factory it has the one that everybody knows ('password'). A key that is * is refused, and
    the whole file with it ('hidden'). *public_key* is a function, asked only where the
    configuration has keys.
    """
    users, settings, keys = config_accounts(document, account)
    if account not in users:
        return ['other' if users else 'account']
    own = str(public_key() or '').split()[1:2] if keys and '*' not in keys else []
    return [loss for loss, lost in (('hidden', '*' in keys), ('key', own and own[0] not in keys),
                                    ('password', str(settings.get('hashed-password') or '*') in ('*', FACTORY_PASSWORD_HASH))) if lost]


def login_guard_shell(filename, document, account, login_loss):
    """Shell that ends with 43 where NVUE on the switch has an account or keys that the file leaves out.

    Only there: on a switch that came up with a release before 5.9 NVUE leaves them alone.
    """
    if not {'account', 'other'}.intersection(login_loss) and config_accounts(document, account)[2]:
        return []
    name = shlex.quote(account)
    stop = lambda reason: f'{{ echo {shlex.quote(reason)} >&2; exit 43; }}'
    lines = [
        # No answer is not "no such account"; 5.0 to 5.3 have no accounts in NVUE and say so in two ways
        f'KNOWN="$(sudo nv show system aaa user {name} --applied -o json 2>&1)" && [ -n "$KNOWN" ] || case "$KNOWN" in',
        '    *"does not exist"*|*"invalid choice"*|*"Invalid Command"*) KNOWN= ;;',
        f'    *) printf "%s\n" "NVUE does not say whether it knows {account}. Nothing was changed: ${{KNOWN:0:120}}" >&2; exit 43 ;;',
        'esac',
    ]
    if 'account' in login_loss:
        return [*lines, '[ -z "$KNOWN" ] || ' + stop(
            f'{filename} names no account under system aaa user. NVUE would delete {account}, and nobody '
            'could log in any more. Nothing was changed. Add the account to the file.')]
    if 'other' in login_loss:
        return [*lines, '[ -z "$KNOWN" ] || ' + stop(
            f'{filename} names accounts under system aaa user, and {account}, with which NFA logs in, is not among '
            'them: NVUE would delete it. Nothing was changed.')]
    return [*lines, 'if printf %s "$KNOWN" | python3 -c ' + shlex.quote(
        'import json, sys\ntext = sys.stdin.read()\n'
        'known = json.JSONDecoder().raw_decode(text[text.find("{"):])[0]\n'
        'sys.exit(not (known.get("ssh") or {}).get("authorized-key"))') + ' 2>/dev/null; then ' + stop(
        f'NVUE has keys for {account} on this switch and {filename} has none. It would write none, and NFA could '
        'not log in any more. Nothing was changed. Add the key of NFA to the file.') + '; fi']


def saved_ztp_key():
    """The key that a new switch gets, from the saved ZTP script."""
    try:
        with open(ZTP_SCRIPT_FILE, encoding='utf-8') as handle:
            return ztp_script_public_key(handle.read())
    except (OSError, UnicodeError):
        return ''


def generated_config_snapshot(hostname, index=None):
    """Select from one locked view. Equivalent legacy duplicates are harmless."""
    if index is None:
        index = generated_config_index()
    aliases = index.get(hostname.lower().rstrip('.'), set()) - {hostname + '.yaml', hostname + '.yml'}
    if aliases:
        raise ValueError(f'Config name {min(aliases)} differs from inventory hostname {hostname}')
    selected = None
    for suffix in ('.yaml', '.yml'):
        name = hostname + suffix
        path = os.path.join(GENERATED_CONFIGS_DIR, name)
        try:
            with open(path, 'rb') as handle:
                raw = handle.read()
        except FileNotFoundError:
            continue
        if not raw:
            raise ValueError(f'Generated config is empty: {name}')
        if selected is None:
            selected = (name, raw)
        elif selected[1] != raw:
            raise ValueError(f'Conflicting .yaml and .yml configs for {hostname}. Keep only one.')
    if selected is None:
        raise ValueError(f'No generated config found for {hostname}')
    validate_generated_config(selected[1])
    return selected


def action_list_generated_configs():
    """List files or preview a single unambiguous config for confirmation."""
    if POST_DATA:
        try:
            hostname = json.loads(POST_DATA).get('hostname')
            if hostname:
                if not isinstance(hostname, str) or not valid_generated_config_name(hostname + '.yaml'):
                    error_json('Invalid device hostname')
                with upgrade_coordinator_lock():
                    name, raw = generated_config_snapshot(hostname)
                account = resolve_device_ssh_username(hostname=hostname)
                result_json({'success': True, 'filename': name,
                             'config_sha256': hashlib.sha256(raw).hexdigest(), 'account': account,
                             'login_loss': config_login_loss(validate_generated_config(raw), account, lambda: get_ssh_key_info()[0])})
        except Exception as exc:
            error_json(str(exc))
    configs = []
    if os.path.isdir(GENERATED_CONFIGS_DIR):
        for f in sorted(os.listdir(GENERATED_CONFIGS_DIR)):
            if valid_generated_config_name(f):
                filepath = os.path.join(GENERATED_CONFIGS_DIR, f)
                stat = os.stat(filepath)
                hostname = f.rsplit('.', 1)[0]
                configs.append({
                    'filename': f,
                    'hostname': hostname,
                    'size': stat.st_size,
                    'mtime': int(stat.st_mtime)
                })
    result_json({"success": True, "configs": configs, "dir": GENERATED_CONFIGS_DIR})

def write_generated_config(path, content):
    """Verify the exact bytes and owner operations before exposing the file."""
    raw = content.encode('utf-8')
    document = validate_generated_config(raw)
    directory = os.path.dirname(path)
    fd, stage = tempfile.mkstemp(prefix='.nvue-', dir=directory)
    try:
        with os.fdopen(fd, 'w+b') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
            handle.seek(0)
            if handle.read() != raw:
                raise OSError('Generated config verification failed')
            os.fchmod(handle.fileno(), 0o664)
        run_checked(['sudo', 'chown', f'{NFA_USER}:www-data', stage], timeout=5)
        os.replace(stage, path)
    finally:
        if os.path.exists(stage):
            os.unlink(stage)
    fsync_directory(directory)
    return document


def action_sync_generated_configs():
    """Copy generated configs from Ansible directory to web root."""
    ansible_dir = os.environ.get('ANSIBLE_DIR', '')
    if not ansible_dir:
        # Try reading from nfa.conf
        try:
            with open('/etc/nfa.conf', 'r') as f:
                for line in f:
                    if line.strip().startswith('ANSIBLE_DIR='):
                        ansible_dir = re.split(r'\s#', line.split('=', 1)[1])[0].strip().strip('"').strip("'")
                        break
        except Exception:
            pass

    if not ansible_dir:
        error_json("ANSIBLE_DIR not configured. Set it in /etc/nfa.conf or configure Ansible directory in install.sh")

    src_dir = os.path.join(ansible_dir, 'files', 'generated_config_folder')
    if not os.path.isdir(src_dir):
        error_json(f"Source directory not found: {src_dir}")

    copied = 0
    errors = []
    login_loss = {}
    with upgrade_coordinator_lock(), inventory_shared_lock():
        upgrade_jobs = reject_provision_source_change_during_upgrade()
        try:
            ensure_managed_directory(GENERATED_CONFIGS_DIR, 0o775)
        except Exception as exc:
            error_json(f'Could not prepare generated config directory: {exc}')

        sources = set(os.listdir(src_dir))
        try:
            mapped = serial_mapping_names()
        except (OSError, ValueError) as exc:
            error_json(f'Could not verify ZTP mappings: {exc}')
        index = generated_config_index(sources)
        for f in sorted(sources):
            if f.endswith(('.yaml', '.yml')):
                src = os.path.join(src_dir, f)
                dst = os.path.join(GENERATED_CONFIGS_DIR, f)
                if not valid_generated_config_name(f):
                    errors.append(f'{f}: invalid generated config filename')
                    continue
                try:
                    check_generated_config_name(f, index, mapped)
                    with open(src, 'r', encoding='utf-8', newline='') as handle:
                        content = handle.read()
                    reserved = reserved_source_error(upgrade_jobs, [f.rsplit('.', 1)[0]])
                    if reserved:
                        try:
                            with open(dst, 'r', encoding='utf-8', newline='') as handle:
                                same = handle.read() == content
                        except OSError:
                            same = False
                        if not same:
                            raise ValueError(reserved)
                        continue
                    for loss in config_login_loss(write_generated_config(dst, content), 'cumulus', saved_ztp_key):
                        login_loss.setdefault(loss, []).append(f)
                    copied += 1
                except Exception as e:
                    errors.append(f"{f}: {str(e)}")

    msg = f"Synced {copied} config(s) from {src_dir}"
    if errors:
        msg += f" ({len(errors)} error(s))"
    result_json({
        "success": not errors,
        "message": msg,
        "error": '; '.join(errors) if errors else '',
        "copied": copied,
        "errors": errors,
        "login_loss": login_loss,
    })

def action_upload_generated_config():
    """Upload a single YAML config file to generated_config_folder."""
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")

    filename = data.get('filename', '')
    content = data.get('content', '')

    if not filename or not content:
        error_json("Missing filename or content")
    if not filename.endswith(('.yaml', '.yml')):
        error_json("Only .yaml/.yml files allowed")
    if not valid_generated_config_name(filename):
        error_json("Invalid filename")

    dest = os.path.join(GENERATED_CONFIGS_DIR, filename)

    with upgrade_coordinator_lock(), inventory_shared_lock():
        reject_provision_source_change_during_upgrade([filename.rsplit('.', 1)[0]])
        try:
            ensure_managed_directory(GENERATED_CONFIGS_DIR, 0o775)
        except Exception as exc:
            error_json(f'Could not prepare generated config directory: {exc}')
        try:
            check_generated_config_name(filename, generated_config_index(), serial_mapping_names())
        except (OSError, ValueError) as exc:
            result_json({'success': False, 'error_code': 'config_conflict', 'error': str(exc)})
        try:
            document = write_generated_config(dest, content)
        except Exception as exc:
            result_json({
                'success': False, 'error_code': 'write_failed',
                'error': f'Generated config was not uploaded: {exc}',
            })

    result_json({"success": True, "message": f"Uploaded {filename}",
                 "login_loss": config_login_loss(document, 'cumulus', saved_ztp_key)})

def action_delete_generated_config():
    """Take one switch configuration out of what ZTP serves."""
    try:
        filename = json.loads(POST_DATA).get('filename')
    except Exception:
        error_json("Invalid JSON data")
    if not valid_generated_config_name(filename):
        error_json("Invalid filename")

    with upgrade_coordinator_lock(), inventory_shared_lock():
        reject_provision_source_change_during_upgrade([filename.rsplit('.', 1)[0]])
        try:
            ensure_managed_directory(GENERATED_CONFIGS_DIR, 0o775)
            os.unlink(os.path.join(GENERATED_CONFIGS_DIR, filename))
        except FileNotFoundError:
            error_json(f'{filename} is not there any more')
        except Exception as exc:
            error_json(f'{filename} was not deleted: {exc}')
        fsync_directory(GENERATED_CONFIGS_DIR)

    result_json({"success": True, "message": f"Deleted {filename}"})

# ======================== DEPLOY GENERATED CONFIG ========================

def deploy_config_to_device(device, server_ip="", config_bytes=None):
    """Verify one canonical target, then replace its NVUE config over SSH."""
    try:
        with canonical_device_mutation(device) as canonical:
            ip = canonical['ip']
            hostname = canonical['hostname']
            order = device.get('deploy_order')
            if order is None and config_bytes is None:
                # Direct calls select the live file here, without a queued snapshot.
                order = next_deploy_order()
            if not order:
                raise ValueError('Missing NVUE deployment order. Start a new deployment.')
            claim_deploy_order(ip, 'generated', order)
            filename = str(device.get('config_filename', ''))
            if filename not in (hostname + '.yaml', hostname + '.yml') or \
                    not valid_generated_config_name(filename):
                raise ValueError('Generated config no longer matches target hostname')
            if config_bytes is None:
                with upgrade_coordinator_lock():
                    selected, config_bytes = generated_config_snapshot(hostname)
                    if filename != selected:
                        raise ValueError('Generated config name changed')
            document = validate_generated_config(config_bytes)
            username = resolve_device_ssh_username(
                hostname=hostname,
                ip=ip,
                explicit=canonical.get('username', '') or device.get('username', ''),
            )
            login_loss = config_login_loss(document, username, lambda: get_ssh_key_info()[0])
            if 'hidden' in login_loss:
                return {'ip': ip, 'hostname': hostname, 'success': False,
                        'error': f'{filename} has * as a key of {username}, as nv config show prints it, and NVUE refuses '
                                 'such a file. Nothing was changed. Write the key itself there, or take the entry out.'}
            if 'key' in login_loss:
                return {'ip': ip, 'hostname': hostname, 'success': False,
                        'error': f'{filename} has keys for {username} without that of NFA. NVUE would write only those, and NFA '
                                 'could not log in any more. Nothing was changed. Add the key of NFA to the file.'}
            encoded_config = base64.b64encode(config_bytes).decode('ascii')
            config_sha256 = hashlib.sha256(config_bytes).hexdigest()
            download_commands = [
                f"printf '%s' {shlex.quote(encoded_config)} | base64 -d > \"$TMP\"",
                f"printf '%s  %s\\n' {shlex.quote(config_sha256)} \"$TMP\" | sha256sum -c -",
            ]
            ssh_opts = ['-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                        '-o', 'StrictHostKeyChecking=no', '-o',
                        'UserKnownHostsFile=/dev/null', '-o', 'LogLevel=ERROR']
            remote_script = '\n'.join([
                'set -eu',
                remote_identity_guard_shell(
                    canonical.get('expected_mac', ''),
                    canonical.get('expected_serial', ''),
                ),
                'TMP="$(mktemp /tmp/nfa-startup.XXXXXX.yaml)"',
                'cleanup() { rm -f -- "$TMP"; }',
                'trap cleanup EXIT',
                *download_commands,
                'test -s "$TMP"',
                *login_guard_shell(filename, document, username, login_loss),
                # What NVUE refuses must not stay behind as a staged change: the next apply of anybody would try it again
                'sudo nv config replace "$TMP" && ' + (
                    # The switch keeps the password that it has. In a shell of its own: sudo logs its arguments
                    'sudo sh -c ' + shlex.quote('''hash=$(awk -F: -v name="$1" '$1 == name { print $2 }' /etc/shadow)
[ -z "$hash" ] || nv set system aaa user "$1" hashed-password "$hash"''') + f' sh {shlex.quote(username)} && '
                    if 'password' in login_loss else '') + 'sudo nv config apply -y || { sudo nv config detach >/dev/null 2>&1; exit 1; }',
                'sudo nv config save',
                'echo NFA_CONFIG_OK',
            ]) + '\n'
            r = subprocess.run(
                ['sudo', '-u', NFA_USER, 'ssh'] + ssh_opts +
                [f'{username}@{ip}', 'bash -s'],
                input=remote_script, capture_output=True, text=True, timeout=120
            )
        if r.returncode == 0 and 'NFA_CONFIG_OK' in r.stdout:
            return {'ip': ip, 'hostname': hostname, 'success': True, 'message': 'Config applied',
                    'config_sha256': config_sha256}
        detail = (r.stderr or r.stdout or 'Command failed').strip()[-300:]
        if r.returncode == 42 or 'identity' in detail.lower():
            detail = 'Identity verification failed: ' + detail
        return {'ip': ip, 'hostname': hostname, 'success': False, 'error': detail}
    except subprocess.TimeoutExpired:
        return {
            'ip': str(device.get('ip', '')),
            'hostname': str(device.get('hostname', '')),
            'success': False,
            'error': 'No answer for 120 s. The switch may still apply this configuration: '
                     'check it before you deploy again.',
        }
    except Exception as e:
        return {
            'ip': str(device.get('ip', '')),
            'hostname': str(device.get('hostname', '')),
            'success': False, 'error': f'Target authorization failed: {e}',
        }

def prepare_generated_config_deploy(data, *, queued=False):
    """Validate generated-config targets and freeze config snapshots under lock."""
    from addressing import normalize_address
    if not isinstance(data, dict):
        return None, None, {'success': False, 'error': 'Invalid JSON data'}

    devices = data.get('devices', [])
    if not devices and data.get('hostname') and data.get('ip'):
        single = {'hostname': data['hostname'], 'ip': data['ip'],
                  'config_sha256': data.get('config_sha256')}
        for key in ('expected_mac', 'expected_serial', 'mac', 'serial'):
            if key in data:
                single[key] = data[key]
        if data.get('username'):
            single['username'] = data['username']
        devices = [single]

    if not isinstance(devices, list) or not devices:
        return None, None, {'success': False, 'error': 'No devices specified'}
    if len(devices) > 1000:
        return None, None, {'success': False, 'error': 'Too many devices selected'}

    try:
        inventory = load_canonical_inventory_bindings(include_monitored=True)
    except Exception as exc:
        return None, None, {'success': False, 'error': f'Could not load current inventory: {exc}'}
    by_target = {
        (binding.get('hostname', '').removesuffix('.').lower(), binding.get('ip', '')): binding
        for binding in inventory
        if binding.get('hostname') and binding.get('ip')
    }
    from parse_devices import SSH_USERNAME_RE
    try:
        ssh_users = _devices_yaml_ssh_users()
    except ValueError as exc:
        return None, None, {'success': False, 'error': str(exc)}
    canonical_devices = []
    seen_ips = set()
    for requested in devices:
        if not isinstance(requested, dict):
            return None, None, {'success': False, 'error': 'Invalid device target'}
        hostname = str(requested.get('hostname', '')).strip()
        raw_ip = str(requested.get('ip', '')).strip()
        raw_username = str(requested.get('username', '') or '').strip()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', hostname):
            return None, None, {'success': False, 'error': 'Invalid device hostname'}
        try:
            ip = normalize_address(raw_ip)
        except ValueError:
            return None, None, {'success': False, 'error': f'Invalid device IP: {raw_ip}'}
        if raw_username and not SSH_USERNAME_RE.fullmatch(raw_username):
            return None, None, {'success': False, 'error': 'Invalid SSH username'}
        binding = by_target.get((hostname.removesuffix('.').lower(), ip))
        if not binding:
            return None, None, {
                'success': False,
                'error_code': 'target_not_in_inventory',
                'error': (
                    f'{hostname} at {ip} no longer matches the current inventory. '
                    'Refresh discovery before deploying.'
                ),
            }
        if ip in seen_ips:
            return None, None, {'success': False, 'error': f'Duplicate deploy target: {ip}'}
        seen_ips.add(ip)
        expected_mac = normalize_identity_mac(binding.get('mac', ''))
        expected_serial = normalize_identity_serial(binding.get('serial', ''))
        if not expected_mac and not expected_serial:
            return None, None, {
                'success': False,
                'error_code': 'identity_unverifiable',
                'error': f'{hostname} has no inventory MAC or serial for identity verification',
            }
        username = resolve_device_ssh_username(
            hostname=binding['hostname'],
            ip=binding['ip'],
            explicit=raw_username,
            user_map=ssh_users,
        )
        try:
            if queued or 'mac' in requested or 'serial' in requested:
                require_selected_identity(requested)
            target = canonicalize_inventory_target({
                'hostname': hostname, 'ip': ip, 'username': username,
                **{key: requested[key] for key in ('expected_mac', 'expected_serial') if key in requested},
            }, [binding])
        except ValueError as exc:
            return None, None, {'success': False, 'error_code': 'target_changed', 'error': str(exc)}
        target['expected_config_sha256'] = requested.get('config_sha256')
        canonical_devices.append(target)

    try:
        with upgrade_coordinator_lock():
            config_snapshots = {}
            index = generated_config_index()
            order = next_deploy_order()
            for dev in canonical_devices:
                dev['deploy_order'] = order
                filename, content = generated_config_snapshot(dev['hostname'], index)
                expected = dev.pop('expected_config_sha256', None)
                digest = hashlib.sha256(content).hexdigest()
                if expected is not None and expected != digest:
                    raise ValueError(f'Config changed for {filename}. Refresh and confirm again.')
                dev['config_filename'] = filename
                dev['config_sha256'] = digest
                config_snapshots[filename] = content
    except Exception as exc:
        return None, None, {'success': False, 'error': f'Could not snapshot generated configs: {exc}'}

    return canonical_devices, config_snapshots, None


def action_deploy_generated_config():
    """Deploy generated NVUE config to one or more switches via SSH."""
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")

    canonical_devices, config_snapshots, err = prepare_generated_config_deploy(data)
    if err is not None:
        result_json(err)

    results = []
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {
            executor.submit(deploy_config_to_device, dev, '',
                            config_snapshots[dev['config_filename']]): dev
            for dev in canonical_devices
        }
        for future in as_completed(futures):
            results.append(future.result())

    results.sort(key=lambda x: x['hostname'])
    ok = sum(1 for r in results if r['success'])
    fail = len(results) - ok

    result_json({
        "success": True,
        "results": results,
        "summary": {"ok": ok, "fail": fail, "total": len(results)}
    })


# ======================== ASYNC DEPLOY JOBS ========================

DEPLOY_JOB_RETENTION = 20
DEPLOY_RESULT_GRACE = 3600


def deploy_jobs_dir():
    return os.path.join(DISCOVERY_JOBS_DIR, 'deploy-jobs')


def ensure_deploy_jobs_dir():
    directory = deploy_jobs_dir()
    os.makedirs(directory, mode=0o2770, exist_ok=True)
    try:
        os.chmod(directory, 0o2770)
    except OSError:
        pass
    return directory


def deploy_job_path(job_id):
    if not re.fullmatch(r'[a-f0-9-]{36}', job_id or ''):
        raise ValueError('Invalid deploy job id')
    return os.path.join(deploy_jobs_dir(), f'{job_id}.json')


@contextmanager
def deploy_job_lock(job_id):
    ensure_deploy_jobs_dir()
    with exclusive_file_lock(deploy_job_path(job_id) + '.lock'):
        yield


@contextmanager
def deploy_coordinator_lock():
    directory = ensure_deploy_jobs_dir()
    with exclusive_file_lock(os.path.join(directory, '.coordinator.lock')):
        yield


def next_deploy_order():
    # Persist separately from prunable job records. Wall time cannot order
    # submissions in one second, or across a clock correction.
    with deploy_coordinator_lock():
        path = os.path.join(deploy_jobs_dir(), '.order')
        try:
            with open(path, encoding='ascii') as handle:
                value = int(handle.read()) + 1
        except FileNotFoundError:
            value = 1
        atomic_write_text(path, str(value) + '\n')
        return value


def read_deploy_claim(ip, kind):
    key = hashlib.sha256(ip.encode()).hexdigest()
    path = os.path.join(ensure_deploy_jobs_dir(), f'.latest-{kind}-{key}')
    try:
        with open(path, encoding='ascii') as handle:
            return path, int(handle.read())
    except FileNotFoundError:
        return path, 0


def claim_deploy_order(ip, kind, order):
    """Called under the device lock, before the first remote operation."""
    path, latest = read_deploy_claim(ip, kind)
    if order < latest:
        raise ValueError('Deployment superseded by a newer request for this device')
    if kind == 'generated' and order == latest:
        # This claim is committed before the SSH write. A missing result
        # after a worker crash cannot tell us whether replace took effect.
        raise ValueError('NVUE deployment outcome unknown. Verify the running config '
                         'before submitting a new deployment.')
    if order > latest:
        atomic_write_text(path, str(order) + '\n')


def save_deploy_job(job):
    ensure_deploy_jobs_dir()
    path = deploy_job_path(job['id'])
    atomic_write_text(path, json.dumps(job, indent=2) + '\n', 0o664)


def load_deploy_job(job_id):
    path = deploy_job_path(job_id)
    if not os.path.exists(path):
        raise FileNotFoundError('Deploy job not found')
    with open(path, 'r', encoding='utf-8') as handle:
        return json.load(handle)


def public_deploy_job(job):
    """Strip internal snapshot payloads before returning a deploy job to the UI."""
    out = dict(job)
    out.pop('config_snapshots_b64', None)
    out.pop('request_aliases', None)
    return out


def list_deploy_jobs(kind=None, unfinished_only=False):
    directory = ensure_deploy_jobs_dir()
    jobs = []
    for name in os.listdir(directory):
        if not name.endswith('.json') or name.startswith('.'):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                job = json.load(handle)
        except Exception:
            continue
        if not isinstance(job, dict) or not job.get('id'):
            continue
        if kind and job.get('kind') != kind:
            continue
        if unfinished_only and job.get('complete'):
            continue
        jobs.append(job)
    jobs.sort(key=lambda item: int(item.get('created_at', 0)), reverse=True)
    return jobs


def resolve_deploy_request_id(request_id):
    """An acknowledged duplicate must remain observable by its own ID."""
    if not os.path.exists(deploy_job_path(request_id)):
        for job in list_deploy_jobs():
            if request_id in job.get('request_aliases', []):
                return job['id']
    return request_id


def prune_deploy_jobs(max_keep=DEPLOY_JOB_RETENTION):
    directory = ensure_deploy_jobs_dir()
    completed = [j for j in list_deploy_jobs() if j.get('complete')]
    # Keep the most recently *finished* jobs and allow a disconnected
    # browser time to read any recent result, even during a burst of jobs.
    def finished(job):
        return int(job.get('completed_at') or job.get('created_at') or 0)
    completed.sort(key=finished, reverse=True)
    cutoff = time.time() - DEPLOY_RESULT_GRACE
    for old in completed[max_keep:]:
        if max_keep and finished(old) >= cutoff:
            continue
        job_id = old.get('id', '')
        if not re.fullmatch(r'[a-f0-9-]{36}', job_id):
            continue
        for suffix in ('.json', '.json.lock', '.json.worker.lock'):
            try:
                os.remove(os.path.join(directory, job_id + suffix))
            except OSError:
                pass


def launch_deploy_worker(job_id):
    env = os.environ.copy()
    env.pop('POST_DATA', None)
    env.pop('POST_DATA_FILE', None)
    env.pop('QUERY_STRING', None)
    env.pop('REQUEST_METHOD', None)
    env.pop('CONTENT_LENGTH', None)
    proc = subprocess.Popen(
        ['/bin/bash', PROVISION_API_SCRIPT, '--deploy-worker', job_id],
        env=env, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
    )
    return proc.pid


def start_deploy_job(kind, devices, *, files=None, disable_ztp=False, config_snapshots=None,
                     request_id=None):
    # The caller can observe a lost start response using the same id, even
    # when the job finished before the connection came back.
    if request_id is not None and (not isinstance(request_id, str) or not re.fullmatch(
            r'[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}', request_id)):
        error_json('Invalid deployment request ID')

    def approval(targets):
        # The canonical targets include the pinned identity and content hash.
        # A submission number and the order of selection are insignificant.
        return [{k: v for k, v in dev.items() if k != 'deploy_order'}
                for dev in sorted(targets, key=lambda d: d['ip'])]

    requested = approval(devices)

    def same_request(saved):
        return (saved.get('kind') == kind
                and saved.get('files', []) == list(files or [])
                and saved.get('disable_ztp', False) == bool(disable_ztp)
                and approval(saved.get('devices', [])) == requested)

    with deploy_coordinator_lock():
        if request_id:
            try:
                saved = load_deploy_job(resolve_deploy_request_id(request_id))
            except FileNotFoundError:
                pass
            else:
                if not same_request(saved):
                    error_json('Deployment request ID already used for another approval')
                return saved
        # Reconnect only if this is still the last approval for *every*
        # target. A slow second switch can keep A open after the first has
        # already received B. A new A then needs its own worker. The claims
        # also cover synchronous writes and jobs pruned since A started.
        jobs = list_deploy_jobs(kind=kind)
        newest = {}
        for job in jobs:
            for dev in job.get('devices') or []:
                if isinstance(dev, dict) and type(dev.get('deploy_order')) is int:
                    ip = dev.get('ip')
                    newest[ip] = max(newest.get(ip, 0), dev['deploy_order'])
        claim_kind = 'base' if kind == 'base_config' else 'generated'
        for saved in jobs:
            if saved.get('complete') or not same_request(saved):
                continue
            if all(type(dev.get('deploy_order')) is int and dev['deploy_order'] > 0
                   and dev['deploy_order'] == newest[dev['ip']]
                   and dev['deploy_order'] >= read_deploy_claim(dev['ip'], claim_kind)[1]
                   for dev in saved['devices']):
                if request_id:
                    # A worker may have appended results since list_deploy_jobs.
                    # Reread under its lock and retain aliases for exactly as
                    # long as the canonical job, including after completion.
                    with deploy_job_lock(saved['id']):
                        saved = load_deploy_job(saved['id'])
                        saved.setdefault('request_aliases', []).append(request_id)
                        save_deploy_job(saved)
                return saved
        now = int(time.time())
        job = {
            'id': request_id or str(uuid.uuid4()),
            'kind': kind,
            'created_at': now,
            'status': 'queued',
            'complete': False,
            'worker_started_at': now,
            'worker_heartbeat': now,
            'devices': devices,
            'total': len(devices),
            'completed': 0,
            'ok': 0,
            'fail': 0,
            'results': [],
        }
        if kind == 'base_config':
            job['files'] = list(files or [])
            job['disable_ztp'] = bool(disable_ztp)
        elif kind == 'generated_config':
            job['config_snapshots_b64'] = {
                name: base64.b64encode(raw).decode('ascii')
                for name, raw in (config_snapshots or {}).items()
            }
        with deploy_job_lock(job['id']):
            save_deploy_job(job)
        try:
            launch_deploy_worker(job['id'])
        except Exception as exc:
            with deploy_job_lock(job['id']):
                job['status'] = 'failed'
                job['complete'] = True
                job['completed_at'] = int(time.time())
                job['error'] = 'Could not start deploy worker: ' + str(exc)[:300]
                job.pop('config_snapshots_b64', None)
                save_deploy_job(job)
        return job


def expire_idle_deployment(job, now):
    """Only for an unowned job with both its worker lock and job lock held."""
    last_progress = max(int(job.get(key) or 0) for key in
                        ('created_at', 'worker_started_at', 'worker_heartbeat'))
    if now - last_progress < 3600:
        return False
    job.update(status='failed', complete=True, completed_at=now,
               error='Deployment idle for an hour. Review the devices and submit a new deployment.')
    job.pop('config_snapshots_b64', None)
    save_deploy_job(job)
    return True


def run_deploy_worker(job_id):
    ensure_deploy_jobs_dir()
    worker_path = deploy_job_path(job_id) + '.worker.lock'
    worker = open(worker_path, 'a+')
    try:
        try:
            fcntl.flock(worker.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with deploy_job_lock(job_id):
            job = load_deploy_job(job_id)
            if job.get('complete') or expire_idle_deployment(job, int(time.time())):
                return
            job['status'] = 'running'
            if not job.get('started_at'):
                job['started_at'] = int(time.time())
            job['worker_heartbeat'] = int(time.time())
            save_deploy_job(job)
            kind = job.get('kind', '')
            devices = list(job.get('devices') or [])
            done_ips = {
                str(item.get('ip', ''))
                for item in (job.get('results') or [])
                if isinstance(item, dict) and item.get('ip')
            }
            files = list(job.get('files') or [])
            disable_ztp = bool(job.get('disable_ztp', False))

        try:
            pending = [dev for dev in devices if str(dev.get('ip', '')) not in done_ips]
            snapshots = {
                name: base64.b64decode(encoded.encode('ascii'), validate=True)
                for name, encoded in (job.get('config_snapshots_b64') or {}).items()
            }
            if kind == 'base_config':
                # Older queues did not pin the selected identity, the file
                # digest or submission order. Validate the entire pending
                # batch before letting even the first worker enter SSH.
                for dev in pending:
                    if (not re.fullmatch(r'[a-f0-9]{64}', str(dev.get('base_manifest', '')))
                            or type(dev.get('deploy_order')) is not int or dev['deploy_order'] <= 0
                            or 'expected_mac' not in dev or 'expected_serial' not in dev):
                        raise ValueError('Incomplete Base Config approval. Refresh and submit a new deployment.')
                    require_selected_identity(dev)
            if kind == 'generated_config':
                # Reject a damaged batch before any of its devices are changed.
                for dev in pending:
                    filename = dev.get('config_filename', '')
                    if filename not in snapshots:
                        raise ValueError('Missing queued generated config snapshot')
                    if dev.get('config_sha256') != hashlib.sha256(snapshots[filename]).hexdigest():
                        raise ValueError('Queued configuration changed or lacks a confirmed digest. '
                                         'Refresh and confirm again.')

            def run_one(dev):
                if kind == 'base_config':
                    return deploy_to_device(dev, files, disable_ztp)
                if kind == 'generated_config':
                    filename = dev.get('config_filename', '')
                    return deploy_config_to_device(dev, '', snapshots[filename])
                raise ValueError(f'Unsupported deploy job kind: {kind}')

            if pending:
                with ThreadPoolExecutor(max_workers=20) as executor:
                    futures = {executor.submit(run_one, dev): dev for dev in pending}
                    for future in as_completed(futures):
                        dev = futures[future]
                        try:
                            res = future.result()
                        except Exception as exc:
                            res = {
                                'ip': dev.get('ip', ''),
                                'hostname': dev.get('hostname', ''),
                                'success': False,
                                'error': str(exc),
                            }
                        with deploy_job_lock(job_id):
                            current = load_deploy_job(job_id)
                            results = list(current.get('results') or [])
                            results.append(res)
                            ok_count = sum(1 for r in results if r.get('success'))
                            fail_count = len(results) - ok_count
                            current['results'] = results
                            current['completed'] = len(results)
                            current['ok'] = ok_count
                            current['fail'] = fail_count
                            current['worker_heartbeat'] = int(time.time())
                            save_deploy_job(current)

            with deploy_job_lock(job_id):
                final = load_deploy_job(job_id)
                results = sorted(
                    list(final.get('results') or []),
                    key=lambda item: str(item.get('hostname', '')),
                )
                ok_count = sum(1 for r in results if r.get('success'))
                fail_count = len(results) - ok_count
                final['results'] = results
                final['completed'] = len(results)
                final['ok'] = ok_count
                final['fail'] = fail_count
                final['summary'] = {
                    'ok': ok_count, 'fail': fail_count, 'total': len(results),
                }
                final['status'] = 'success'
                final['complete'] = True
                final['completed_at'] = int(time.time())
                final['worker_heartbeat'] = int(time.time())
                final.pop('config_snapshots_b64', None)
                final.pop('error', None)
                save_deploy_job(final)
            try:
                with deploy_coordinator_lock():
                    prune_deploy_jobs()
            except Exception:
                pass
        except BaseException as exc:
            with deploy_job_lock(job_id):
                failed_job = load_deploy_job(job_id)
                failed_job['status'] = 'failed'
                failed_job['complete'] = True
                failed_job['completed_at'] = int(time.time())
                failed_job['worker_heartbeat'] = int(time.time())
                failed_job['error'] = str(exc)[:500]
                failed_job.pop('config_snapshots_b64', None)
                save_deploy_job(failed_job)
    finally:
        try:
            fcntl.flock(worker.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        worker.close()


def recover_deploy_worker(job_id, *, allow_restart=True):
    """Reserve each retry once. Never terminate a slow worker holding its lock."""
    with open(deploy_job_path(job_id) + '.worker.lock', 'a+') as worker:
        try:
            fcntl.flock(worker.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with deploy_job_lock(job_id):
            job = load_deploy_job(job_id)
            now = int(time.time())
            if job.get('complete') or now - job.get('worker_heartbeat', 0) <= 180:
                return
            if expire_idle_deployment(job, now):
                return job
            if not allow_restart:
                return
            attempts = job.get('restart_attempts', 0)
            if attempts >= 3:
                job.update(status='failed', complete=True, completed_at=now,
                           error=job.get('restart_error') or 'Deploy worker did not resume')
                job.pop('config_snapshots_b64', None)
                save_deploy_job(job)
                return
            job.update(restart_attempts=attempts + 1, worker_heartbeat=now)
            save_deploy_job(job)
    try:
        launch_deploy_worker(job_id)
    except Exception as exc:
        with deploy_job_lock(job_id):
            job = load_deploy_job(job_id)
            if not job.get('complete') and job.get('worker_heartbeat') == now:
                job['restart_error'] = 'Cannot restart deploy worker: ' + str(exc)[:300]
                job['worker_heartbeat'] = 0
                save_deploy_job(job)


def _action_deploy_status(expected_kind):
    try:
        data = json.loads(POST_DATA)
        request_id = data.get('job_id', '')
        job_id = resolve_deploy_request_id(request_id)
        with deploy_job_lock(job_id):
            job = load_deploy_job(job_id)
    except FileNotFoundError as exc:
        result_json({'success': False, 'error_code': 'job_not_found', 'error': str(exc)})
    except Exception as exc:
        error_json(str(exc))
    if job.get('kind') != expected_kind:
        error_json('Deploy job type mismatch')
    if not job.get('complete'):
        heartbeat = max(int(job.get('worker_heartbeat', 0) or 0),
                        int(job.get('worker_started_at', 0) or 0))
        if time.time() - heartbeat > 180:
            try:
                recover_deploy_worker(job_id, allow_restart=data.get('observe_only') is not True)
                with deploy_job_lock(job_id):
                    job = load_deploy_job(job_id)
            except Exception as exc:
                error_json(f'Could not recover deploy job: {exc}')
    response = {'success': True, 'job': public_deploy_job(job)}
    # The browser may only know the ID it submitted if the start reply was
    # lost. Confirm that one alias, without exposing other clients' IDs.
    if request_id != job_id and request_id in job.get('request_aliases', []):
        response['merged_request_id'] = request_id
    result_json(response)


def _action_deploy_active(expected_kind):
    # Page load may retire abandoned approvals, but never start work.
    active, expired = [], []
    for job in list_deploy_jobs(kind=expected_kind, unfinished_only=True):
        if time.time() - job.get('worker_heartbeat', 0) >= 3600:
            closed = recover_deploy_worker(job['id'], allow_restart=False)
            if closed:
                expired.append({'id': job['id'], 'total': job.get('total', 0)})
                continue
        active.append(public_deploy_job(job))
    result_json({'success': True, 'job': active[0] if active else None,
                 'jobs': active, 'expired': expired})


def action_base_deploy_start():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    try:
        requested_devices, files, disable_ztp = prepare_base_config_deploy(data, queued=True)
    except ValueError as exc:
        error_json(str(exc))
    job = start_deploy_job(
        'base_config', requested_devices, files=files, disable_ztp=disable_ztp,
        request_id=data.get('request_id'),
    )
    result_json({'success': True, 'job': public_deploy_job(job)})


def action_base_deploy_status():
    _action_deploy_status('base_config')


def action_base_deploy_active():
    _action_deploy_active('base_config')


def action_config_deploy_start():
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON data")
    canonical_devices, config_snapshots, err = prepare_generated_config_deploy(data, queued=True)
    if err is not None:
        result_json(err)
    job = start_deploy_job(
        'generated_config', canonical_devices, config_snapshots=config_snapshots,
        request_id=data.get('request_id'),
    )
    result_json({'success': True, 'job': public_deploy_job(job)})


def action_config_deploy_status():
    _action_deploy_status('generated_config')


def action_config_deploy_active():
    _action_deploy_active('generated_config')

# ======================== UPDATE ROLE ========================

def action_update_role():
    """Update an active binding and its monitored role in one transaction."""
    from addressing import normalize_address
    try:
        data = json.loads(POST_DATA)
        hostname = data.get('hostname', '').strip()
        ip = data.get('ip', '').strip()
        role = data.get('role', '').strip().lower()
    except (ValueError, AttributeError):
        error_json('Invalid JSON data')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', hostname):
        error_json('Valid hostname required')
    if role and not re.fullmatch(r'[a-z0-9_.-]+', role):
        error_json('Invalid role')
    if ip:
        try:
            ip = normalize_address(ip)
        except ValueError:
            error_json('Invalid IP address')

    devices_file = os.path.join(NFA_DIR, 'devices.yaml')
    with open(INVENTORY_LOCK_FILE, 'a+') as lock:
        if 'flock_inventory_exclusive' in globals():
            flock_inventory_exclusive(lock)
        else:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        journal = None
        try:
            if not os.path.exists(devices_file):
                raise ValueError('devices.yaml not found')
            if data.get('revision') and data['revision'] != inventory_revision():
                raise ValueError('Inventory changed. Reload before updating a role.')
            rows, source = dhcp_hosts_bindings_unlocked(with_source=True)
            selected = None
            name_key = hostname.rstrip('.').casefold()
            for row in rows:
                address = normalize_address(row['ip']) if row.get('ip') else ''
                if row.get('hostname', '').rstrip('.').casefold() != name_key:
                    if address and address == ip:
                        raise ValueError(f'IP {ip} is already used by another binding')
                    continue
                if selected is not None or not address or (ip and ip != address):
                    raise ValueError('Inventory hostname and address do not match')
                mac = str(row.get('mac') or '').lower()
                if row.get('commented') or (':' not in address and row.get('dhcp', True)
                                             and (mac in ('', '-') or 'x' in mac)):
                    raise ValueError('Cannot update a disabled or planned binding')
                selected = row
                hostname, ip = row['hostname'], address

            # YAML-only devices still support a hostname-only request. Do
            # not convert a stale role edit into an IP move or a rename.
            target = {'ip': ip, 'hostname': hostname, 'role': role, 'dhcp': False}
            content, _ = sync_bindings_to_devices_yaml(
                [target], [], write=False, role_only=True,
                previous=[selected] if selected and source == 'inventory' else None)
            from parse_devices import validate_inventory_candidate
            validate_inventory_candidate(content, NFA_DIR)
            if selected is not None and source == 'inventory':
                selected['role'] = role
                inventory = json.dumps({'bindings': rows, 'timestamp': time.time()}, indent=2) + '\n'
                candidates = [(INVENTORY_FILE, inventory, 0o664), (devices_file, content, 0o664)]
                journal = begin_provision_transaction('inventory-save', candidates, None, None)
                mark_provision_transaction(journal, 'activating')
                atomic_write_text(INVENTORY_FILE, inventory, 0o664)
            atomic_write_text(devices_file, content, 0o664)
            if journal:
                sync_provision_transaction_targets(journal)
                mark_provision_transaction(journal, 'committed')
                _clear_provision_transaction()
        except Exception as exc:
            detail = str(exc)
            if journal and journal.get('phase') != 'committed':
                try:
                    rollback_provision_transaction(journal)
                except Exception as rollback_error:
                    detail += '; rollback pending recovery: ' + str(rollback_error)
            error_json('Failed to update role: ' + detail)
        result_json({'success': True, 'revision': inventory_revision(),
                     'message': f"Role updated: {hostname} -> {role or '(none)'}"})

# ======================== LIST ROLES ========================

def action_rebuild_devices_yaml():
    """Rebuild devices.yaml from inventory bindings.
    - Grouped by role (comment header per group)
    - Sorted by IP within each group
    - Active entries: normal YAML lines
    - Planned entries (no valid MAC): commented with #
    - Entries without role: placed in 'ungrouped' section
    - Preserves defaults and endpoint_hosts from existing file
    """
    try:
        data = json.loads(POST_DATA)
    except Exception:
        error_json("Invalid JSON")
    
    try:
        bindings = normalize_inventory_bindings(data.get('bindings') if isinstance(data, dict) else None)
    except ValueError as exc:
        error_json(str(exc))
    client_revision = str(data.get('revision', '')).strip()
    initial_revision = inventory_revision()
    # Callers that omit 'revision' opt out of the conflict check (legacy API behavior).
    if client_revision and client_revision != initial_revision:
        result_json({'success': False, 'error_code': 'inventory_conflict',
                     'error': 'Inventory changed on the server. Reload before rebuilding.',
                     'revision': initial_revision})
    devices_file = os.path.join(NFA_DIR, 'devices.yaml')
    
    # Use the same missing-MAC policy as Discover's inventory export.
    try:
        content, active_count, planned_count = render_inventory_devices_yaml(bindings)
    except Exception as exc:
        error_json(f"Failed to render devices.yaml: {exc}")

    # Commit only if none of the canonical inventory files changed while the
    # candidate was being rendered.
    backup_path = None
    with exclusive_file_lock(INVENTORY_LOCK_FILE):
        current_revision = inventory_revision()
        if current_revision != initial_revision:
            result_json({'success': False, 'error_code': 'inventory_conflict',
                         'error': 'Inventory changed while devices.yaml was being rebuilt.',
                         'revision': current_revision})
        try:
            from parse_devices import validate_inventory_candidate
            validate_inventory_candidate(content, NFA_DIR)
        except (ImportError, OSError, ValueError) as exc:
            error_json(str(exc))
        if os.path.exists(devices_file):
            backup_path = f"{devices_file}.bak"
            try:
                shutil.copy2(devices_file, backup_path)
            except Exception:
                backup_path = None
        try:
            atomic_write_text(devices_file, content, 0o664)
        except Exception as exc:
            error_json(f"Failed to write: {exc}")
        # A concurrent save after lock release must invalidate this view.
        rebuilt_revision = inventory_revision()
    
    msg = f"devices.yaml rebuilt: {active_count} active, {planned_count} planned (commented)"
    if backup_path:
        msg += f". Backup: {os.path.basename(backup_path)}"
    result_json({"success": True, "message": msg, "active": active_count,
                 "planned": planned_count, "revision": rebuilt_revision})

def action_list_roles():
    """List all unique roles from devices.yaml for dropdown population."""
    roles = set()
    try:
        devices_file = os.path.join(NFA_DIR, 'devices.yaml')
        if os.path.exists(devices_file):
            import yaml
            with open(devices_file, 'r') as f:
                ddata = yaml.safe_load(f) or {}
            devices_section = ddata.get('devices', ddata)
            if isinstance(devices_section, dict):
                for ip, info in devices_section.items():
                    if ip in ('defaults', 'endpoint_hosts'):
                        continue
                    if isinstance(info, str):
                        # Role characters as in parse_devices.py ('-', '.' valid)
                        m = re.match(r'^.+?\s+@([A-Za-z0-9_.-]+)$', info.strip())
                        if m:
                            roles.add(m.group(1).lower())
                    elif isinstance(info, dict):
                        r = info.get('role', '')
                        if r:
                            roles.add(r.lower())
    except Exception:
        pass
    # Also include roles from inventory.json
    try:
        if os.path.exists(INVENTORY_FILE):
            with open(INVENTORY_FILE, 'r') as f:
                inv = json.load(f)
            for b in inv.get('bindings', []):
                r = b.get('role', '').strip().lower()
                if r:
                    roles.add(r)
    except Exception:
        pass
    result_json({"success": True, "roles": sorted(roles)})

# ======================== HANDOVER TRACKING ========================

def _load_tracking_support():
    """Load the lifecycle helper from the configured NFA installation."""
    if NFA_DIR not in sys.path:
        sys.path.insert(0, NFA_DIR)
    try:
        from tracking_config import (
            TrackingConfigError,
            TrackingConflictError,
            TrackingValidationError,
            get_tracking_payload,
            save_tracking,
        )
    except Exception as exc:
        raise RuntimeError("Tracking API support is unavailable") from exc
    return (
        TrackingConfigError,
        TrackingConflictError,
        TrackingValidationError,
        get_tracking_payload,
        save_tracking,
    )


def action_get_tracking():
    """Return the effective state of every switch in devices.yaml."""
    try:
        (
            TrackingConfigError,
            _TrackingConflictError,
            TrackingValidationError,
            get_tracking_payload,
            _save_tracking,
        ) = _load_tracking_support()
    except Exception:
        result_json({
            'success': False,
            'error_code': 'tracking_unavailable',
            'error': 'Tracking API support is unavailable',
        })
    try:
        payload = get_tracking_payload(
            os.path.join(NFA_DIR, 'devices.yaml'),
            os.path.join(NFA_DIR, 'tracking.yaml'),
        )
        result_json(payload)
    except TrackingValidationError as exc:
        result_json({
            'success': False,
            'error_code': 'tracking_validation',
            'error': str(exc),
        })
    except TrackingConfigError as exc:
        result_json({
            'success': False,
            'error_code': 'tracking_unavailable',
            'error': str(exc),
        })
    except Exception:
        result_json({
            'success': False,
            'error_code': 'tracking_unavailable',
            'error': 'Tracking configuration could not be read',
        })


def _save_tracking_as_collector(request):
    """Run the atomic writer as NFA_USER, which owns the 0750 config dir."""
    if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9._-]*[$]?', NFA_USER):
        raise RuntimeError('Configured NFA service user is invalid')
    helper = os.path.join(NFA_DIR, 'tracking_config.py')
    if not os.path.isfile(helper):
        raise RuntimeError('Tracking API support is unavailable')
    helper_arguments = [
        sys.executable,
        helper,
        'save-json',
        '--devices', os.path.join(NFA_DIR, 'devices.yaml'),
        '--tracking', os.path.join(NFA_DIR, 'tracking.yaml'),
        '--changed-by', os.environ.get('NFA_AUTH_USER', ''),
        '--file-group', 'www-data',
    ]
    try:
        service_account = pwd.getpwnam(NFA_USER)
    except KeyError as exc:
        raise RuntimeError('Configured NFA service user is unavailable') from exc
    if os.geteuid() == service_account.pw_uid:
        command = helper_arguments
    else:
        # Native installs intentionally keep NFA_DIR at 0750.  The existing
        # sudoers policy permits this fixed bash launcher as NFA_USER; all
        # variable values remain positional argv and are never shell-expanded.
        command = [
            'sudo', '-n', '-H', '-u', NFA_USER,
            '/usr/bin/bash', '-c', 'exec "$@"', '--',
        ] + helper_arguments
    try:
        completed = subprocess.run(
            command,
            input=json.dumps(request, separators=(',', ':')),
            capture_output=True,
            text=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError('Tracking save timed out') from exc
    except OSError as exc:
        raise RuntimeError('Tracking writer could not be started') from exc
    if completed.returncode != 0 or not completed.stdout.strip():
        raise RuntimeError('Tracking writer failed')
    try:
        payload = json.loads(completed.stdout)
    except (TypeError, ValueError) as exc:
        raise RuntimeError('Tracking writer returned an invalid response') from exc
    if not isinstance(payload, dict) or 'success' not in payload:
        raise RuntimeError('Tracking writer returned an invalid response')
    return payload


def action_save_tracking():
    """Atomically replace the desired handed-over switch set."""
    if os.environ.get('REQUEST_METHOD', 'GET').upper() != 'POST':
        result_json({
            'success': False,
            'error_code': 'method_not_allowed',
            'error': 'POST method required',
        })
    try:
        request = json.loads(POST_DATA)
    except (TypeError, ValueError):
        result_json({
            'success': False,
            'error_code': 'tracking_validation',
            'error': 'Invalid JSON',
        })
    if not isinstance(request, dict):
        result_json({
            'success': False,
            'error_code': 'tracking_validation',
            'error': 'JSON body must be an object',
        })

    try:
        # Backup/restore and Setup editors own the global configuration lock;
        # Provision inventory writers own the inventory lock.  Take both in
        # the installer's canonical global -> inventory order so neither can
        # replace devices/tracking between revision validation and publish.
        with _exclusive_regular_lock(
                CONFIG_LOCK_FILE, DEFAULT_CONFIG_LOCK_FILE), \
             exclusive_file_lock(INVENTORY_LOCK_FILE):
            payload = _save_tracking_as_collector(request)
        result_json(payload)
    except Exception as exc:
        result_json({
            'success': False,
            'error_code': 'tracking_write_failed',
            'error': str(exc) or 'Handover assignments could not be saved',
        })

# ======================== ZTP TAB BULK LOAD ========================

def action_load_ztp_tab():
    """Load all ZTP tab data in a single request to avoid multiple CGI startups."""
    result = {}

    # ZTP script
    try:
        result['ztp_script'] = ztp_script_snapshot()
    except Exception as e:
        result['ztp_script'] = {"success": False, "error": str(e)}

    # SSH key
    try:
        pub_key, key_type, key_file = get_ssh_key_info()
        result['ssh_key'] = {"success": True, "public_key": pub_key or "", "key_type": key_type or "", "key_file": key_file or "",
                             "key_state": "present" if pub_key else collector_key_state()}
    except Exception as e:
        result['ssh_key'] = {"success": False, "error": str(e)}

    # OS images
    try:
        result['os_images'] = ztp_image_listing(result['ztp_script'].get('content', ''))
    except Exception as e:
        result['os_images'] = {"success": False, "error": str(e)}

    result['serial_mapping'] = serial_mapping_result()

    # Generated configs
    try:
        configs = []
        if os.path.isdir(GENERATED_CONFIGS_DIR):
            for f in sorted(os.listdir(GENERATED_CONFIGS_DIR)):
                if f.endswith(('.yaml', '.yml')):
                    filepath = os.path.join(GENERATED_CONFIGS_DIR, f)
                    stat = os.stat(filepath)
                    configs.append({'filename': f, 'hostname': f.rsplit('.', 1)[0], 'size': stat.st_size, 'mtime': int(stat.st_mtime)})
        result['generated_configs'] = {"success": True, "configs": configs}
    except Exception as e:
        result['generated_configs'] = {"success": False, "error": str(e)}

    result['success'] = True
    result_json(result)

# ======================== ROUTER ========================

# Every action takes an object. Anything else was a traceback and an empty answer.
if POST_DATA.strip() and not POST_DATA.lstrip().startswith('{'):
    error_json('JSON body must be an object')

# Any process entering Provision waits behind an active inventory transaction.
# If the previous writer was killed after publishing its durable marker, finish
# that recovery before readers, schedulers or workers consume mixed generations.
try:
    # Detached workers can wait out an active transaction; CGI requests get
    # the bounded wait so they refuse with busy JSON instead of a nginx 504.
    recover_pending_provision_transaction(
        bounded=ACTION not in ('discovery-worker', 'discovery-schedule',
                               'upgrade-resume', 'upgrade-worker'))
except Exception as recovery_exc:
    if ACTION in ('discovery-worker', 'discovery-schedule', 'upgrade-resume',
                  'upgrade-worker'):
        print(
            'Provision transaction recovery failed: ' + str(recovery_exc),
            file=sys.stderr,
        )
        sys.exit(1)
    result_json({
        'success': False,
        'error_code': 'provision_recovery_failed',
        'error': 'A previous Provision save could not be recovered: ' +
                 str(recovery_exc),
    })

if ACTION == 'discovery-worker':
    run_discovery_worker(DISCOVERY_JOB_ID)
    sys.exit(0)
elif ACTION == 'deploy-worker':
    run_deploy_worker(DEPLOY_JOB_ID)
    sys.exit(0)
elif ACTION == 'discovery-schedule':
    run_discovery_schedule()
    sys.exit(0)
elif ACTION == 'upgrade-resume':
    resume_upgrade_workers()
    sys.exit(0)
elif ACTION == 'upgrade-worker':
    run_upgrade_worker(UPGRADE_JOB_ID)
    sys.exit(0)
elif ACTION == 'list-bindings':
    action_list_bindings()
elif ACTION == 'save-bindings':
    action_save_bindings()
elif ACTION == 'get-ztp-script':
    action_get_ztp_script()
elif ACTION == 'save-ztp-script':
    action_save_ztp_script()
elif ACTION == 'dhcp-service-status':
    action_dhcp_service_status()
elif ACTION == 'dhcp-service-control':
    action_dhcp_service_control()
elif ACTION == 'get-dhcp-hosts':
    hosts_path = get_dhcp_hosts_path()
    bindings = parse_dhcp_hosts(hosts_path, strict=False)
    annotate_bindings_with_pool(bindings)
    result_json({"success": True, "bindings": bindings, "file": hosts_path})
elif ACTION == 'get-dhcp-config':
    action_get_dhcp_config()
elif ACTION == 'save-dhcp-config':
    action_save_dhcp_config()
elif ACTION == 'dhcp-leases':
    action_dhcp_leases()
elif ACTION == 'dhcp-log':
    action_dhcp_log()
elif ACTION == 'list-devices':
    action_list_devices()
elif ACTION == 'deploy-base-config':
    action_deploy_base_config()
elif ACTION == 'base-deploy-start':
    action_base_deploy_start()
elif ACTION == 'base-deploy-status':
    action_base_deploy_status()
elif ACTION == 'base-deploy-active':
    action_base_deploy_active()
elif ACTION == 'upgrade-candidates':
    action_upgrade_candidates()
elif ACTION == 'upgrade-precheck':
    action_upgrade_precheck()
elif ACTION == 'upgrade-start':
    action_upgrade_start()
elif ACTION == 'upgrade-status':
    action_upgrade_status()
elif ACTION == 'upgrade-active':
    action_upgrade_active()
elif ACTION == 'upgrade-cancel':
    action_upgrade_cancel()
elif ACTION == 'upgrade-release':
    action_upgrade_release()
elif ACTION == 'ping-scan':
    # Legacy: replaced by subnet-scan. Kept for backward compat.
    action_ping_scan()
elif ACTION == 'subnet-scan':
    action_subnet_scan()
elif ACTION == 'discovery-start':
    action_discovery_start()
elif ACTION == 'discovery-status':
    action_discovery_status()
elif ACTION == 'discovery-active':
    action_discovery_active()
elif ACTION == 'discovery-cache':
    action_get_discovery_cache()
elif ACTION == 'save-post-provision':
    action_save_post_provision()
elif ACTION == 'get-ssh-key':
    action_get_ssh_key()
elif ACTION == 'generate-ssh-key':
    action_generate_ssh_key()
elif ACTION == 'import-ssh-key':
    action_import_ssh_key()
elif ACTION == 'list-os-images':
    action_list_os_images()
elif ACTION == 'upload-os-image':
    action_upload_os_image()
elif ACTION == 'delete-os-image':
    action_delete_os_image()
elif ACTION == 'get-serial-mapping':
    action_get_serial_mapping()
elif ACTION == 'save-serial-mapping':
    action_save_serial_mapping()
elif ACTION == 'list-generated-configs':
    action_list_generated_configs()
elif ACTION == 'sync-generated-configs':
    action_sync_generated_configs()
elif ACTION == 'upload-generated-config':
    action_upload_generated_config()
elif ACTION == 'delete-generated-config':
    action_delete_generated_config()
elif ACTION == 'deploy-generated-config':
    action_deploy_generated_config()
elif ACTION == 'config-deploy-start':
    action_config_deploy_start()
elif ACTION == 'config-deploy-status':
    action_config_deploy_status()
elif ACTION == 'config-deploy-active':
    action_config_deploy_active()
elif ACTION == 'load-ztp-tab':
    action_load_ztp_tab()
elif ACTION == 'update-role':
    action_update_role()
elif ACTION == 'list-roles':
    action_list_roles()
elif ACTION == 'rebuild-devices-yaml':
    action_rebuild_devices_yaml()
elif ACTION == 'get-tracking':
    action_get_tracking()
elif ACTION == 'save-tracking':
    action_save_tracking()
else:
    error_json(f"Unknown action: {ACTION}")

PYTHON_SCRIPT
