#!/bin/bash
# inventory-api.sh - Inventory / Bootstrap design API
# Backend for the Inventory page (P2P + IPAM + rack/unit upload, versioning, and
# deterministic artifact generation).
#
# Mirrors the fabric-api.sh / ai-api.sh conventions:
#   - auth-guard.sh admin gate (same session check as run-device-command)
#   - Content-Type: application/json on every path, including errors
#   - all logic in a stdlib-only python3 heredoc
#
# Versioned design state lives under AI_STATE_DIR/inventory/{p2p,ipam,locations}/ using the
# same 2770 setgid + atomic-write conventions as the rest of the AI state. The
# ACTIVE design is additionally PUBLISHED into the web-served monitor-results
# directory (active-p2p.json / active-ipam.json) so the browser and Ask-AI
# [P2P:]/[IPAM:] tools can fetch it for client-side joins.
#
# Every artifact APPLY reuses setup_safety.py (run as the nfa user, exactly
# like edit-topology.sh / edit-devices.sh) so it inherits that helper's
# validation, atomic write, and .bak backup, and requires an explicit confirm
# token tying the write to the previewed content. Nothing is ever silently
# overwritten.

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

# Load allowlisted config through the fixed, root-owned parser (same as ai-api.sh).
if [[ -x /usr/local/bin/nfa-config ]]; then
    eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
fi

NFA_DIR="${NFA_DIR:-/home/nfa/nfa}"
NFA_USER="${NFA_USER:-nfa}"
WEB_ROOT="${WEB_ROOT:-/var/www/html}"
AI_STATE_DIR="${AI_STATE_DIR:-/var/lib/nfa/ai}"
INVENTORY_KEEP="${INVENTORY_KEEP:-10}"

PROVISION_STATE_DIR="${NFA_PROVISION_STATE_DIR:-/var/lib/nfa/provision-state}"
DIRECT_WRITE_STATE_DIR="${NFA_DIRECT_WRITE_STATE_DIR:-$PROVISION_STATE_DIR/config-write-journals}"

# Helper + target paths (same locations edit-topology.sh / edit-devices.sh use).
SETUP_SAFETY="$(dirname "$0")/setup_safety.py"
AI_GENERATE="$(dirname "$0")/ai_generate.py"
PARSE_DEVICES="$NFA_DIR/parse_devices.py"
TOPOLOGY_EDGES="$NFA_DIR/topology_edges.py"
TOPOLOGY_FILE="$WEB_ROOT/topology.dot"
TOPOLOGY_CONFIG_FILE="$WEB_ROOT/topology_config.yaml"
DEVICES_FILE="$NFA_DIR/devices.yaml"
INVENTORY_LOCK="$WEB_ROOT/.inventory.lock"

# Auth: identical session guard to the rest of the appliance. The read-only
# active-design fetch is available to any logged-in user (operators need it
# when the published static copy is missing); every other action stays admin.
source "$(dirname "$0")/auth-guard.sh"
ACTION=$(echo "$QUERY_STRING" | grep -oP 'action=\K[^&]*' | head -1)
KIND=$(echo "$QUERY_STRING"   | grep -oP 'kind=\K[^&]*'   | head -1)
if [[ "$ACTION" == "active-design" || "$ACTION" == "device-locations" ]]; then
    # The LLDP page reads both, also for a Cable Check session (the login
    # page opens it without a password). Of the designs that session gets the
    # cabling one, which is what the page asks for, and not the addressing.
    require_auth_or_cable
    if [[ "$NFA_AUTH_ROLE" == "cable" && "$ACTION" == "active-design" \
            && -n "$KIND" && "$KIND" != "p2p" ]]; then
        _guard_deny 403 "Not available to a Cable Check session"
    fi
else
    require_admin
fi

echo "Content-Type: application/json"
echo "Cache-Control: no-store"
echo "X-Content-Type-Options: nosniff"
echo ""

QS_VERSION=$(echo "$QUERY_STRING" | grep -oP 'version=\K[^&]*' | head -1)
QS_MODE=$(echo "$QUERY_STRING"    | grep -oP 'mode=\K[^&]*'    | head -1)
QS_SCOPE=$(echo "$QUERY_STRING"   | grep -oP 'scope=\K[^&]*'   | head -1)
QS_MGMT=$(echo "$QUERY_STRING"    | grep -oP 'mgmt=\K[^&]*'    | head -1)
QS_ROLES=$(echo "$QUERY_STRING"   | grep -oP 'roles=\K[^&]*'   | head -1)

# Read the raw request body binary-safe (uploads are xlsx). Large/binary bodies
# overflow the kernel per-string env limit on exec, so always spool to a file.
# Enforce the size ceiling BEFORE spooling (mirrors setup-api.sh) so an
# oversized upload — including the pre-parsed JSON 'data' path — never lands
# on disk at all.
MAX_BODY_BYTES=33554432
POST_DATA_FILE=""
if [ "$REQUEST_METHOD" = "POST" ] && [ -n "$CONTENT_LENGTH" ] && [ "$CONTENT_LENGTH" -gt 0 ] 2>/dev/null; then
    if ! [[ "$CONTENT_LENGTH" =~ ^[0-9]+$ ]] || [ "${#CONTENT_LENGTH}" -gt 10 ] \
        || [ "$((10#$CONTENT_LENGTH))" -gt "$MAX_BODY_BYTES" ]; then
        echo '{"success": false, "error": "Request body exceeds the 32 MiB limit"}'
        exit 0
    fi
    POST_DATA_FILE=$(mktemp /tmp/nfa-inventory.XXXXXX) || POST_DATA_FILE=""
    if [ -n "$POST_DATA_FILE" ]; then
        trap 'rm -f "$POST_DATA_FILE"' EXIT
        dd bs=4096 count=$(( (CONTENT_LENGTH + 4095) / 4096 )) \
            iflag=fullblock 2>/dev/null | head -c "$CONTENT_LENGTH" > "$POST_DATA_FILE"
    fi
fi

export NFA_DIR NFA_USER WEB_ROOT AI_STATE_DIR INVENTORY_KEEP
export DIRECT_WRITE_STATE_DIR SETUP_SAFETY AI_GENERATE PARSE_DEVICES TOPOLOGY_EDGES
export TOPOLOGY_FILE TOPOLOGY_CONFIG_FILE DEVICES_FILE INVENTORY_LOCK
export ACTION KIND QS_VERSION QS_MODE QS_SCOPE QS_MGMT QS_ROLES POST_DATA_FILE CONTENT_TYPE
# Uploaded designs are checked against the VLAN profiles the fabric is built
# from, so a host cannot be handed a switch's own gateway/SVI address.
export ANSIBLE_DIR

python3 << 'PYTHON_END'
import base64
from contextlib import contextmanager
import hashlib
import fcntl
import io
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile

sys.dont_write_bytecode = True

WEB_ROOT = os.environ.get('WEB_ROOT', '/var/www/html')
NFA_DIR = os.environ.get('NFA_DIR', '/home/nfa/nfa')
NFA_USER = os.environ.get('NFA_USER', 'nfa')
NFA_GROUP = os.environ.get('NFA_GROUP', 'www-data')
AI_STATE_DIR = os.environ.get('AI_STATE_DIR', '/var/lib/nfa/ai')
DIRECT_WRITE_STATE_DIR = os.environ.get('DIRECT_WRITE_STATE_DIR', '')
SETUP_SAFETY = os.environ.get('SETUP_SAFETY', '')
PARSE_DEVICES = os.environ.get('PARSE_DEVICES', '')
TOPOLOGY_EDGES = os.environ.get('TOPOLOGY_EDGES', '')
TOPOLOGY_FILE = os.environ.get('TOPOLOGY_FILE', '')
TOPOLOGY_CONFIG_FILE = os.environ.get('TOPOLOGY_CONFIG_FILE', '')
DEVICES_FILE = os.environ.get('DEVICES_FILE', '')
INVENTORY_LOCK = os.environ.get('INVENTORY_LOCK', '')
ANSIBLE_DIR = os.environ.get('ANSIBLE_DIR', '')
ACTION = os.environ.get('ACTION', '')
KIND = os.environ.get('KIND', '')
QS_VERSION = os.environ.get('QS_VERSION', '')
QS_MODE = os.environ.get('QS_MODE', '')
QS_SCOPE = os.environ.get('QS_SCOPE', '')
QS_MGMT = os.environ.get('QS_MGMT', '')
QS_ROLES = os.environ.get('QS_ROLES', '')
POST_DATA_FILE = os.environ.get('POST_DATA_FILE', '')

INVENTORY_DIR = os.path.join(AI_STATE_DIR, 'inventory')
MR_DIR = os.path.join(WEB_ROOT, 'monitor-results')

# ai_generate / ai_p2p / ai_ipam live next to this script in the web root.
if WEB_ROOT not in sys.path:
    sys.path.insert(0, WEB_ROOT)
_HERE = os.path.dirname(os.path.abspath(SETUP_SAFETY)) if SETUP_SAFETY else WEB_ROOT
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import ai_generate  # noqa: E402
import ai_p2p       # noqa: E402
import device_locations  # noqa: E402
import inventory_bundle  # noqa: E402

INVENTORY_KEEP = inventory_bundle.version_limit()


def fail(msg, **extra):
    out = {'success': False, 'error': str(msg)}
    out.update(extra)
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0)


def ok(**data):
    out = {'success': True}
    out.update(data)
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0)


# --------------------------------------------------------------------------
# State directory + atomic writes (same shape as ai-api.sh _save_json_state)
# --------------------------------------------------------------------------

def ensure_dir(path, mode=0o2770):
    try:
        os.makedirs(path, mode=mode, exist_ok=True)
        return
    except PermissionError:
        pass
    for cmd in (
        ['sudo', '-n', 'mkdir', '-p', path],
        ['sudo', '-n', 'chown', '%s:%s' % (NFA_USER, NFA_GROUP), path],
        ['sudo', '-n', 'chmod', '2770', path],
    ):
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            fail('Cannot create inventory state directory: %s'
                 % (result.stderr.strip() or path))


def atomic_write(path, text, mode=0o660):
    directory = os.path.dirname(path)
    ensure_dir(directory)
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix='.%s.tmp-' % os.path.basename(path), dir=directory)
        os.fchmod(fd, mode)
        with os.fdopen(fd, 'w') as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        tmp = None
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def load_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------
# setup_safety.py bridge (validation + atomic write + .bak, run as nfa user)
# --------------------------------------------------------------------------

def run_setup_safety(args, stdin_text=''):
    if not SETUP_SAFETY or not os.path.exists(SETUP_SAFETY):
        return None, 'Setup safety helper is missing; repair the installation'
    cmd = ['sudo', '-n', '-H', '-u', NFA_USER, '/usr/bin/bash', '-c',
           'exec python3 "$@"', '--', SETUP_SAFETY] + list(args)
    try:
        proc = subprocess.run(cmd, input=stdin_text, capture_output=True,
                              text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, 'Configuration write helper failed: %s' % exc
    out = (proc.stdout or '').strip()
    if not out:
        return None, (proc.stderr or '').strip() or 'Configuration write helper returned nothing'
    try:
        return json.loads(out), None
    except ValueError:
        return None, 'Configuration write helper returned invalid JSON'


def read_devices_text():
    result, _ = run_setup_safety(
        ['read-devices', '--target', DEVICES_FILE, '--managed-root', NFA_DIR,
         '--inventory-lock', INVENTORY_LOCK,
         '--direct-write-state-dir', DIRECT_WRITE_STATE_DIR])
    if isinstance(result, dict) and result.get('success'):
        return result.get('content', ''), result.get('revision')
    try:
        with open(DEVICES_FILE, 'r', encoding='utf-8') as fh:
            return fh.read(), None
    except OSError:
        return '', None


# --------------------------------------------------------------------------
# Versioned design storage
# --------------------------------------------------------------------------

_KIND_DIRS = {'p2p': os.path.join(INVENTORY_DIR, 'p2p'),
              'ipam': os.path.join(INVENTORY_DIR, 'ipam'),
              'locations': os.path.join(INVENTORY_DIR, 'locations')}
_VERSION_RE = re.compile(r'^\d+-[0-9a-f]{8}\.json$')


def kind_dir(kind):
    path = _KIND_DIRS.get(kind)
    if not path:
        fail("kind must be 'p2p', 'ipam' or 'locations'")
    return path


def active_pointer_path(kind):
    return os.path.join(kind_dir(kind), 'active.json')


def list_versions(kind):
    return inventory_bundle.list_versions(kind_dir(kind))


@contextmanager
def publication_lock():
    # monitor.sh locks this same inode across design staging and the web tree swap.
    fd = os.open(WEB_ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


@contextmanager
def activation_lock():
    # Setup restore shares this lock even when it uses a different web root.
    # Always take the publication lock first when both locks are needed.
    ensure_dir(INVENTORY_DIR)
    with open(os.path.join(INVENTORY_DIR, '.activation.lock'), 'a') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fail('Inventory is being updated. Refresh and retry.')
        yield


def require_ipam_structure(data):
    try:
        inventory_bundle.validate_ipam_structure(data)
    except ValueError as exc:
        fail(str(exc))


def store_version(kind, filename, data, raw_bytes):
    if kind == 'ipam':
        require_ipam_structure(data)
    directory = kind_dir(kind)
    ensure_dir(directory)
    sha = hashlib.sha256(raw_bytes).hexdigest()[:8]
    wrapper = {
        'kind': kind,
        'filename': filename,
        'sha': sha,
        'summary': summarize(kind, data),
        'data': data,
    }
    with publication_lock(), activation_lock():
        ts = int(time.time())
        version = inventory_bundle.write_version(directory, wrapper, ts, INVENTORY_KEEP)
    return version, wrapper['summary']


def load_version(kind, version=''):
    directory = kind_dir(kind)
    if not version:
        version = (load_json(active_pointer_path(kind)) or {}).get('active', '')
    if not version:
        return None, ''
    if not _VERSION_RE.match(version):
        fail('invalid version id')
    wrapper = load_json(os.path.join(directory, version))
    if not wrapper:
        return None, version
    return wrapper, version


def summarize(kind, data):
    if kind == 'locations':
        return {'total_locations': len(data.get('locations', []))}
    if kind == 'p2p':
        data = public_design(kind, {'data': data})
        try:
            resolved = len(ai_p2p.expected_links(data))
        except Exception:
            resolved = 0
        conns = data.get('connections', []) if isinstance(data, dict) else []
        return {
            'total_connections': data.get('total_connections', len(conns)) if isinstance(data, dict) else 0,
            'resolved_links': resolved,
            'unresolved': sum(1 for c in conns if c.get('unresolved')),
        }
    return {
        'total_records': data.get('total_records', 0) if isinstance(data, dict) else 0,
        'subnets': len(data.get('subnets', [])) if isinstance(data, dict) else 0,
        'hosts': len(data.get('hosts', [])) if isinstance(data, dict) else 0,
        'fabric': len(data.get('fabric', [])) if isinstance(data, dict) else 0,
        'l3_links': len(data.get('l3_links', [])) if isinstance(data, dict) else 0,
    }


# --------------------------------------------------------------------------
# Request body parsing (multipart file upload OR JSON with base64 / canonical)
# --------------------------------------------------------------------------

def read_body_bytes():
    if POST_DATA_FILE and os.path.exists(POST_DATA_FILE):
        try:
            with open(POST_DATA_FILE, 'rb') as fh:
                return fh.read()
        except OSError:
            return b''
    return b''


def parse_multipart(body, content_type):
    match = re.search(r'boundary=("?)([^";]+)\1', content_type)
    if not match:
        return {}, {}
    boundary = ('--' + match.group(2)).encode()
    files, fields = {}, {}
    for part in body.split(b'\r\n' + boundary):
        part = part.strip(b'\r\n')
        if not part or part == b'--':
            continue
        if b'\r\n\r\n' not in part:
            continue
        head, payload = part.split(b'\r\n\r\n', 1)
        head_text = head.decode('utf-8', 'replace')
        name_m = re.search(r'name="([^"]*)"', head_text)
        file_m = re.search(r'filename="([^"]*)"', head_text)
        if not name_m:
            continue
        payload = payload.rstrip(b'\r\n')
        if file_m and file_m.group(1):
            files[name_m.group(1)] = (file_m.group(1), payload)
        else:
            fields[name_m.group(1)] = payload.decode('utf-8', 'replace')
    return files, fields


def parse_json_body(body):
    try:
        return json.loads(body.decode('utf-8', 'replace'))
    except ValueError:
        return None


def infer_kind(filename, given):
    if given in ('p2p', 'ipam', 'locations'):
        return given
    low = filename.lower()
    if re.search(r'location|rack[-_ ]?unit', low):
        return 'locations'
    if re.search(r'ipam|ip[-_ ]?alloc|addressing|subnet', low):
        return 'ipam'
    if re.search(r'p2p|connection|cabl|point[-_ ]?to[-_ ]?point', low):
        return 'p2p'
    return ''


def fabric_owned_addresses():
    """{address: "VLAN 7 even_ip"} for addresses the switches assign themselves.

    A VRR pair takes three addresses per VLAN: the shared virtual IP plus one for
    each switch. Handing any of them to a host puts a device on an address the
    fabric already answers for, which only surfaces much later as a duplicate-IP
    finding instead of as the planning mistake it is.
    """
    ansible_dir = (ANSIBLE_DIR or '').strip()
    if not ansible_dir or ansible_dir.lower() == 'none':
        return {}
    path = os.path.join(ansible_dir, 'inventory', 'group_vars', 'all',
                        'vlan_profiles.yaml')
    try:
        import yaml
        with open(path, 'r', encoding='utf-8') as handle:
            data = yaml.safe_load(handle) or {}
    except Exception:
        return {}
    profiles = data.get('vlan_profiles')
    if not isinstance(profiles, dict):
        return {}
    owned = {}
    for profile in profiles.values():
        vlans = (profile or {}).get('vlans')
        if not isinstance(vlans, dict):
            continue
        for vlan_id, vlan in vlans.items():
            if not isinstance(vlan, dict):
                continue
            for key in ('vrr_vip', 'even_ip', 'odd_ip'):
                raw = vlan.get(key)
                if not raw:
                    continue
                addr = str(raw).split('/')[0].strip()
                try:
                    addr = str(ipaddress.ip_address(addr))
                except ValueError:
                    continue
                owned.setdefault(addr, 'VLAN %s %s' % (vlan_id, key))
    return owned


def warn_on_fabric_owned_addresses(design):
    """Append a warning per host address that collides with a switch's own."""
    if not isinstance(design, dict):
        return
    owned = fabric_owned_addresses()
    if not owned:
        return
    # The design also lists the switches with their own SVI and VRR rows,
    # which are the very addresses this check compares against. Reporting
    # them filled the first ten entries and hid a real collision behind "...".
    # A plan without a table of its switches has only their names to tell.
    try:
        switch_names = ai_generate.switch_names_from_ipam(design)
        called_switch = lambda name: (ai_generate._map_switch_role('', name) is not None
                                      and not ai_generate._NONSWITCH_RE.search(name))
    except Exception:
        switch_names, called_switch = set(), lambda name: False
    collisions = []
    for host in design.get('hosts') or []:
        hostname = (host or {}).get('hostname') or '(unnamed)'
        # The set already contains unambiguous short labels. Never shorten
        # a second, different FQDN into one of those labels.
        if (switch_names and ai_generate.ai_p2p._device_name(hostname) in switch_names) or called_switch(hostname):
            continue
        for assignment in (host or {}).get('assignments') or []:
            addr = (assignment or {}).get('ip')
            try:
                address_key = str(ipaddress.ip_interface(str(addr).strip()).ip)
            except ValueError:
                continue
            role = owned.get(address_key)
            if role:
                collisions.append('%s %s (%s) is %s' % (
                    hostname,
                    (assignment or {}).get('role_or_interface') or 'address',
                    addr, role))
    if not collisions:
        return
    warnings = design.setdefault('warnings', [])
    warnings.append(
        'design assigns %d address(es) that the switches configure on '
        'themselves; a device on one of these collides with the fabric: %s'
        % (len(collisions), '; '.join(collisions[:10])
           + ('; ...' if len(collisions) > 10 else '')))


def parse_design(kind, filename, filebytes):
    suffix = os.path.splitext(filename)[1].lower()
    if suffix in ('.xlsx', '.xlsm', '.xltx', '.xltm') and not zipfile.is_zipfile(io.BytesIO(filebytes)):
        raise ValueError('the workbook is protected with a password, or is an old .xls: save it in Excel as .xlsx without a password'
                         if filebytes.startswith(b'\xd0\xcf\x11\xe0') else
                         'the file is damaged or no Excel workbook: save or download it once more')
    if kind == 'locations':
        return device_locations.parse_upload(filebytes, filename)
    if suffix in ('.xlsx', '.xlsm', '.xltx', '.xltm'):
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(suffix=suffix, prefix='nfa-upl-')
            with os.fdopen(fd, 'wb') as fh:
                fh.write(filebytes)
            if kind == 'p2p':
                import ai_p2p as _p
                design = _p.parse_workbook(tmp)
            else:
                import ai_ipam as _i
                design = _i.parse_workbook(tmp)
                warn_on_fabric_owned_addresses(design)
            # The parser names the copy it has read, Ask-AI and the analysis
            # name the file of the user.
            design['source_file'] = os.path.basename(filename)
            return design
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    if suffix == '.json':
        text = filebytes.decode('utf-8', 'replace')
        if kind == 'p2p':
            import ai_p2p as _p
            return _p.load_connections(text)
        obj = json.loads(text)
        inventory_bundle.validate_ipam_structure(obj)
        warn_on_fabric_owned_addresses(obj)
        return obj
    raise ValueError('unsupported file type %r (expected .xlsx/.xlsm/.json)' % suffix)


# --------------------------------------------------------------------------
# Publish active design into the web-served monitor-results directory
# --------------------------------------------------------------------------

def public_design(kind, wrapper):
    data = dict(wrapper.get('data') or {})
    # Keep the original grouped design in the immutable version and backup.
    if kind == 'p2p' and not isinstance(data.get('connections'), list) and isinstance(data.get('connections_by_type'), dict):
        data['connections'] = ai_p2p.load_connections(data)['connections']
    return data


def publish_active(kind, wrapper):
    published = public_design(kind, wrapper)
    published['_active_version'] = wrapper.get('version') or wrapper.get('sha', '')
    pointer = load_json(active_pointer_path(kind)) or {}
    published['_activated_at'] = pointer.get('ts', wrapper.get('ts', 0))
    published['_source_file'] = wrapper.get('filename', '')
    text = json.dumps(published, ensure_ascii=False)
    target = os.path.join(MR_DIR, 'active-%s.json' % kind)
    # Prefer a direct atomic write (monitor-results is normally www-data
    # writable); fall back to setup_safety save-text as the nfa user.
    tmp = None
    try:
        os.makedirs(MR_DIR, exist_ok=True)
        directory = MR_DIR
        fd, tmp = tempfile.mkstemp(prefix='.active-%s.tmp-' % kind, dir=directory)
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, 'w') as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
        tmp = None
        return True, None
    except (OSError, PermissionError):
        # Never leak the temp file into the web-served directory.
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        result, err = run_setup_safety(
            ['save-text', '--request-json', '--target', target,
             '--managed-root', WEB_ROOT,
             '--direct-write-state-dir', DIRECT_WRITE_STATE_DIR],
            json.dumps({'content': text}))
        if isinstance(result, dict) and result.get('success'):
            return True, None
        return False, err or (result or {}).get('error') or 'publish failed'


def refresh_active_copy(kind, wrapper, version, *, activating=False):
    """Keep the web copy current or remove it so clients can use the API."""
    wrapper['version'] = version
    published, error = publish_active(kind, wrapper)
    if not published:
        target = os.path.join(MR_DIR, 'active-%s.json' % kind)
        copy = load_json(target)
        if not isinstance(copy, dict) or copy.get('_active_version') != version:
            try:
                os.unlink(target)
            except FileNotFoundError:
                pass
            except OSError as exc:
                error = '%s. Could not remove stale published design.' % error
                if activating and kind in ('p2p', 'ipam'):
                    raise OSError(error) from exc
    return published, error


# --------------------------------------------------------------------------
# Confirm-token gate for artifact apply
# --------------------------------------------------------------------------

def content_token(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def optional_active(kind, warnings=None):
    # Only the absence of an active pointer means no mapping was configured.
    # A missing active version could conceal a conflicting physical location.
    def unavailable(message):
        if warnings is None:
            fail(message)
        warnings.append(message)
        return {}, ''

    try:
        with open(active_pointer_path(kind), encoding='utf-8') as fh:
            pointer = json.load(fh)
    except FileNotFoundError:
        return {}, ''
    except (OSError, ValueError):
        return unavailable('Cannot read the active %s pointer' % kind)
    version = pointer.get('active') if isinstance(pointer, dict) else None
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        return unavailable('Invalid active %s pointer' % kind)
    wrapper, version = load_version(kind, version)
    if not isinstance(wrapper, dict) or not isinstance(wrapper.get('data'), dict):
        return unavailable('Active %s version is unavailable. Select a readable version in Inventory.' % kind)
    data = public_design(kind, wrapper)
    rows = data.get('locations' if kind == 'locations' else 'connections')
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return unavailable('Invalid active %s data' % kind)
    return data, version


def location_preview(wrapper, version):
    design = device_locations.validate_design(wrapper.get('data') or {})
    p2p, p2p_version = optional_active('p2p')
    result = device_locations.resolve_locations(p2p, design)
    warnings = list(design.get('warnings', []))
    try:
        inventory, _ = read_devices_text()
    except (OSError, subprocess.SubprocessError):
        inventory = ''
    known = set()
    inventory_available = False
    if inventory:
        try:
            import yaml
        except ImportError:
            _, entries = ai_generate._parse_existing_devices(inventory)
            known = {device_locations.hostname_key(e['hostname']) for e in entries}
            inventory_available = bool(entries)
            warnings.append('YAML support is unavailable; inventory matching uses the limited devices.yaml reader')
        else:
            try:
                config = yaml.safe_load(inventory) or {}
                if not isinstance(config, dict) or not isinstance(config.get('devices', {}), dict):
                    raise ValueError('devices.yaml must contain a devices mapping')
                for entry in config.get('devices', {}).values():
                    hostname = entry.get('hostname', '') if isinstance(entry, dict) else str(entry).split('@', 1)[0]
                    if hostname:
                        known.add(device_locations.hostname_key(str(hostname)))
                inventory_available = True
            except (yaml.YAMLError, ValueError, TypeError):
                known.clear()
                warnings.append('devices.yaml could not be parsed; inventory matches are unavailable until the inventory is corrected')
    else:
        warnings.append('devices.yaml could not be read; inventory matches are unavailable')
    candidate_hosts = {device_locations.hostname_key(row['hostname']) for row in design['locations']}
    candidate_conflicts = []
    for conflict in result['conflicts']:
        if device_locations.hostname_key(conflict['hostname']) in candidate_hosts:
            candidate_conflicts.append(conflict)
        else:
            warnings.append('Existing P2P issue outside this mapping: %s' % conflict['message'])
    conflicts = {device_locations.hostname_key(c['hostname']) for c in candidate_conflicts}
    rows = [dict(row, match='matched' if device_locations.hostname_key(row['hostname']) in known else 'unmatched',
                 conflict=device_locations.hostname_key(row['hostname']) in conflicts) for row in design['locations']]
    matched = sum(row['match'] == 'matched' for row in rows)
    unmatched = len(rows) - matched
    if unmatched and inventory_available:
        warnings.append('%d device(s) are not present in devices.yaml; exact hostname matching is used' % unmatched)
    token = content_token(json.dumps({'version': version, 'data': wrapper.get('data'),
                                     'p2p_version': p2p_version, 'p2p': p2p}, sort_keys=True))
    return {'version': version, 'filename': wrapper.get('filename', ''), 'rows': rows,
            'counts': {'total': len(rows), 'matched': matched, 'unmatched': unmatched,
                       'conflicts': len(candidate_conflicts)},
            'conflicts': candidate_conflicts, 'warnings': warnings, 'token': token,
            'can_activate': not candidate_conflicts}


def action_device_locations():
    p2p, _ = optional_active('p2p')
    locations, _ = optional_active('locations')
    shut = device_locations.shut_ports(os.path.join(NFA_DIR, 'lldp-results', 'lldp_neighbors.json'))
    ok(shut_ports=shut, **device_locations.resolve_locations(p2p, locations))


def action_location_template():
    ok(filename='rack-unit-template.csv',
       content='Hostname,Rack,U-Pos\r\ndc1-leaf-01,C1,6-7\r\ndc1-leaf-02,C1,12-13\r\n')


def action_preview_locations():
    wrapper, version = load_version('locations', QS_VERSION)
    if not wrapper:
        fail('Rack / Unit Mapping version not found')
    ok(**location_preview(wrapper, version))


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------

def action_upload():
    body = read_body_bytes()
    if not body:
        fail('empty upload')
    content_type = os.environ.get('CONTENT_TYPE', '')
    kind = KIND
    filename = ''
    filebytes = b''
    if 'multipart/form-data' in content_type:
        files, fields = parse_multipart(body, content_type)
        kind = fields.get('kind', kind)
        if files:
            _, (filename, filebytes) = next(iter(files.items()))
    else:
        payload = parse_json_body(body)
        if not isinstance(payload, dict):
            fail('unrecognized upload body (expected multipart form or JSON)')
        kind = payload.get('kind', kind)
        filename = payload.get('filename', '')
        if payload.get('content_b64'):
            try:
                filebytes = base64.b64decode(payload['content_b64'])
            except (ValueError, TypeError):
                fail('content_b64 is not valid base64')
        elif isinstance(payload.get('data'), dict):
            # Pre-parsed canonical design passed straight through.
            k = infer_kind(filename, kind)
            if k not in ('p2p', 'ipam', 'locations'):
                fail("kind must be 'p2p', 'ipam' or 'locations'")
            data = (device_locations.validate_design(payload['data'], filename)
                    if k == 'locations' else payload['data'])
            version, summary = store_version(k, filename or 'design.json', data, body)
            ok(kind=k, version=version, filename=filename or 'design.json', summary=summary)
    if not filebytes:
        fail('no file content in upload')
    kind = infer_kind(filename, kind)
    if kind not in ('p2p', 'ipam', 'locations'):
        fail("kind must be 'p2p', 'ipam' or 'locations' (could not infer from filename)")
    if len(filebytes) > 64 * 1024 * 1024:
        fail('upload too large')
    try:
        data = parse_design(kind, filename or ('design.xlsx' if kind else ''), filebytes)
    except Exception as exc:
        fail('parse failed: %s' % exc)
    version, summary = store_version(kind, filename or 'design', data, filebytes)
    ok(kind=kind, version=version, filename=filename, summary=summary,
       warnings=(data.get('warnings', [])[:20] if isinstance(data, dict) else []))


def action_list():
    ensure_dir(INVENTORY_DIR)
    # Self-heal: an activation whose publish step failed (or a wiped
    # monitor-results) leaves the active pointer without its web-served copy.
    # Every Inventory page load repairs that quietly.
    republished = {}
    errors = {}
    for kind in ('p2p', 'ipam', 'locations'):
        target = os.path.join(MR_DIR, 'active-%s.json' % kind)
        # A broken pointer must not prevent listing usable versions,
        # including those from which the operator can recover this kind.
        pointer = active_pointer_path(kind)
        if not os.path.exists(pointer):
            continue
        record = load_json(pointer)
        version = record.get('active') if isinstance(record, dict) else None
        if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
            errors[kind] = 'Invalid active version. Select a valid design to restore it.'
            continue
        wrapper, version = load_version(kind, version)
        if not isinstance(wrapper, dict) or not isinstance(wrapper.get('data'), dict):
            errors[kind] = 'Active design unavailable. Select another version.'
            continue
        if kind == 'ipam':
            try:
                inventory_bundle.validate_ipam_structure(wrapper['data'])
            except ValueError as exc:
                errors[kind] = str(exc)
                continue
        copy = load_json(target)
        if isinstance(copy, dict) and copy.get('_active_version') == version:
            continue
        okp, perr = refresh_active_copy(kind, wrapper, version)
        republished[kind] = True if okp else (perr or 'publish failed')
    ok(versions={kind: list_versions(kind) for kind in _KIND_DIRS},
       keep=INVENTORY_KEEP, republished=republished, version_errors=errors)


def action_active_design():
    kind = KIND or 'p2p'
    if kind not in ('p2p', 'ipam', 'locations'):
        fail("kind must be 'p2p', 'ipam' or 'locations'")
    wrapper, version = load_version(kind, '')
    if not wrapper:
        fail('no active %s design' % kind)
    # Results and Matrix read the version store on each refresh. Avoid a
    # write per reader when the static cabling copy is already current.
    copy = load_json(os.path.join(MR_DIR, 'active-p2p.json')) if kind == 'p2p' else None
    if isinstance(copy, dict) and copy.get('_active_version') == version:
        published, perr = True, None
    else:
        published, perr = refresh_active_copy(kind, wrapper, version)
    payload = public_design(kind, wrapper)
    payload['_active_version'] = version
    payload['_source_file'] = wrapper.get('filename', '')
    ok(kind=kind, version=version, published=published, publish_error=perr,
       design=payload)


def action_activate():
    body = read_body_bytes()
    payload = parse_json_body(body) if body else {}
    if not isinstance(payload, dict):
        payload = {}
    kind = payload.get('kind') or KIND
    version = payload.get('version') or QS_VERSION
    if kind not in ('p2p', 'ipam', 'locations'):
        fail("kind must be 'p2p', 'ipam' or 'locations'")
    # Serialize P2P and location activation so neither can race past the
    # other's conflict check between preview and publishing.
    with activation_lock():
        activate_version(kind, version, payload)


def activate_version(kind, version, payload):
    wrapper, version = load_version(kind, version)
    if not wrapper:
        fail('version not found')
    activation_conflicts = []
    activation_warnings = []
    if kind == 'ipam':
        require_ipam_structure(wrapper.get('data'))
    elif kind == 'locations':
        preview = location_preview(wrapper, version)
        if payload.get('confirm') != preview['token']:
            fail('confirm token missing or stale; preview the Rack / Unit Mapping again before applying')
        if not preview['can_activate']:
            fail('Resolve Rack / Unit conflicts before applying the mapping', conflicts=preview['conflicts'])
    elif kind == 'p2p':
        # Keep P2P recoverable even when both active pointers are broken.
        # The location endpoint stays unavailable until the mapping is fixed.
        locations, _ = optional_active('locations', activation_warnings)
        result = device_locations.resolve_locations(public_design(kind, wrapper), locations)
        if locations:
            # Cabling activation keeps its existing behavior. Conflicted
            # rack metadata is reported and omitted by the location join.
            activation_conflicts = result['conflicts']
        unread = result.get('unread')
        if unread:
            activation_warnings.append(
                'The rack unit of %d device(s) is not a unit or a range, such as 6 or 6-7, so they have no place: %s%s.' % (
                    len(unread), ', '.join(unread[:4]), ' and %d more' % (len(unread) - 4) if len(unread) > 4 else ''))
    pointer = active_pointer_path(kind)
    prior = load_json(pointer)
    if prior is not None:
        # A single silent backup of the prior active pointer (no diff UI).
        try:
            atomic_write(pointer + '.bak', json.dumps(prior, ensure_ascii=False))
        except OSError:
            pass
    atomic_write(pointer, json.dumps({'active': version, 'ts': int(time.time())}))
    try:
        published, perr = refresh_active_copy(kind, wrapper, version, activating=True)
    except OSError as exc:
        # Static consumers (including Ask-AI and the export CGI) cannot
        # resolve a split between the pointer and an undeletable old copy.
        # Restore the old choice under both locks before replying.
        if prior is None:
            os.unlink(pointer)
        else:
            atomic_write(pointer, json.dumps(prior, ensure_ascii=False))
        fail('%s activation cancelled. %s Repair publication permissions and retry.' % (kind.upper(), exc))
    ok(kind=kind, version=version, published=published,
       publish_error=perr, summary=wrapper.get('summary', {}), conflicts=activation_conflicts,
       warnings=activation_warnings)


def action_delete():
    body = read_body_bytes()
    payload = parse_json_body(body) if body else {}
    if not isinstance(payload, dict):
        payload = {}
    kind = payload.get('kind') or KIND
    version = payload.get('version') or QS_VERSION
    if kind not in ('p2p', 'ipam', 'locations'):
        fail("kind must be 'p2p', 'ipam' or 'locations'")
    if not version or not _VERSION_RE.match(str(version)):
        fail('invalid version id')
    with activation_lock():
        directory = kind_dir(kind)
        active = (load_json(active_pointer_path(kind)) or {}).get('active', '')
        if version == active:
            fail('cannot delete the active version; activate another version first')
        path = os.path.join(directory, version)
        if not os.path.exists(path):
            fail('version not found')
        try:
            os.unlink(path)
        except OSError as exc:
            fail('delete failed: %s' % exc)
    ok(kind=kind, version=version, versions=list_versions(kind))


def action_bootstrap_status():
    # Feature probe for the optional Bootstrap Advisor. No advisor backend
    # ships yet; a future backend flips available to reveal the panel.
    ok(available=False)


def action_validate():
    kind = KIND or 'p2p'
    if kind not in ('p2p', 'ipam', 'locations'):
        fail("kind must be 'p2p', 'ipam' or 'locations'")
    wrapper, version = load_version(kind, QS_VERSION)
    if not wrapper:
        fail('no %s design (upload and activate one first)' % kind)
    data = public_design(kind, wrapper) if kind == 'p2p' else wrapper.get('data') or {}
    if kind == 'locations':
        preview = location_preview(wrapper, version)
        ok(kind=kind, version=version, report={
            'issues': [{'severity': 'error', 'kind': 'location-conflict', 'message': c['message']}
                       for c in preview['conflicts']],
            'counts': preview['counts'], 'warnings': preview['warnings']})
    if kind == 'p2p':
        # Judge the sub-port names generate-topology will write.
        port_warnings = []
        device_aliases, port_aliases, live_ports = _design_inputs(data, port_warnings)
        report = ai_generate.validate_p2p(
            data, live_ports=live_ports, device_aliases=device_aliases, port_aliases=port_aliases)
        for message in port_warnings:
            report['issues'].append({'severity': 'warning', 'kind': 'lldp-scan-mismatch',
                                     'message': message})
        try:
            unknown = unknown_switches(ai_generate.p2p_to_topology_dot(
                data, device_aliases=device_aliases, port_aliases=port_aliases, live_ports=live_ports))
        except ValueError:
            unknown = ''    # the report above names the cables that contradict each other
        if unknown:
            report['issues'].append({'severity': 'warning', 'kind': 'switch-not-monitored', 'message': unknown})
    else:
        report = validate_ipam(data)
    ok(kind=kind, version=version, report=report)


# What is shared on purpose: a gateway on every leaf, a VTEP address on both
# switches of a pair, a virtual address on each server that can take it over.
GATEWAY_PORT_RE = re.compile(r'^(?:vlan|svi|irb|br)', re.I)
PAIR_PORT_RE = re.compile(r'^(?:lo|vtep)', re.I)
PLACE_NAME_RE = re.compile(r'(?:network|net|subnet|broadcast|bcast)(?: ?(?:address|id))?|reserved|free|spare|unused|available', re.I)
VIRTUAL_PORT_RE = re.compile(r'vip|virtual|cluster|floating|anycast|vrrp|shared', re.I)
ROUTER_NAME_RE = re.compile(r'(?:^|[-_.\d])(?:gw|gateway|router|rtr|fw|firewall|nat|vpn|lb)(?:$|[-_.\d])', re.I)


def plan_address(text):
    try:
        return ipaddress.ip_address(str(text or '').strip())
    except ValueError:
        return None


def plan_network(ip, mask=''):
    try:
        return ipaddress.ip_interface('%s/%s' % (ip, mask) if mask else str(ip)).network
    except ValueError:
        return None


def address_issues(data):
    """Addresses of the plan that cannot work as they stand, beside the name they are written for."""
    rows = [(host.get('hostname'), a.get('role_or_interface'), a.get('ip'), a.get('prefixlen_or_mask'), a.get('gateway'), a.get('vrf'))
            for host in data.get('hosts', []) for a in host.get('assignments', [])]
    rows += [(link.get(side + '_host'), link.get(side + '_if'), link.get(side + '_ip'), link.get('mask'), '', link.get('vrf'))
             for link in data.get('l3_links', []) for side in ('a', 'b')]
    rows += [(record.get('hostname'), port, record.get(key), '', '', '') for record in data.get('fabric', [])
             for key, port in (('loopback_ip', 'loopback'), ('mgmt_ip', 'management'))]
    rows = [(str(name or ''), str(port or ''), plan_address(ip), plan_network(ip, mask) if mask else None, plan_address(gateway),
             str(vrf or '').lower()) for name, port, ip, mask, gateway, vrf in rows]
    # The two ends of a link are each other's gateway: that says nothing.
    subnets = [(plan_network(record.get('prefix')), record) for record in data.get('subnets', [])]
    gateways = {plan_address(record.get('gateway')) for net, record in subnets if net and net.num_addresses > 4}
    gateways |= {gateway for _, _, _, net, gateway, _ in rows if net and net.num_addresses > 4}
    same = ai_generate.device_identity(data)
    listed = ai_generate.switch_names_from_ipam(data)       # by its role, whatever its name is
    issues, owners, networks, strange = [], {}, {}, set()
    for name, _, _, net, _, _ in rows:
        networks.setdefault(same(name), set()).add(net)
    for name, port, ip, net, gateway, vrf in rows:
        # A link-local address (fe80::1, 169.254.0.1 of a peer link) is one on its link alone,
        # and a list of every address of a subnet has rows called network and broadcast.
        if not name or ip is None or ip.is_link_local or PLACE_NAME_RE.fullmatch(name):
            continue
        what = '%s of %s%s' % (ip, name, ' (%s)' % port if port else '')
        switch = same(name) in listed or ai_generate._map_switch_role('', name) is not None
        owners.setdefault((ip, vrf), {}).setdefault(same(name), (what, port, switch))
        if net and net.version == 4 and net.num_addresses > 2 and ip in (net.network_address, net.broadcast_address):
            issues.append({'severity': 'error', 'kind': 'address-unusable', 'message': '%s is the %s address of %s' % (
                what, 'network' if ip == net.network_address else 'broadcast', net)})
        # The one default gateway of a server stands beside each of its addresses.
        if (net and net.num_addresses > 4 and gateway and (same(name), gateway) not in strange
                and not any(other and gateway in other for other in networks[same(name)])):
            strange.add((same(name), gateway))
            issues.append({'severity': 'warning', 'kind': 'gateway-outside',
                           'message': '%s: its gateway %s is not in %s' % (what, gateway, net)})
        if ip in gateways and not switch and not ROUTER_NAME_RE.search(name):
            issues.append({'severity': 'warning', 'kind': 'address-is-gateway', 'message': '%s is a gateway of the plan' % what})
    for (ip, vrf), found in owners.items():
        ports = [port for _, port, _ in found.values()]
        switches = all(switch for _, _, switch in found.values())
        if (len(found) < 2 or ip in gateways or all(port == 'management' for port in ports)     # the last: named already
                or all(VIRTUAL_PORT_RE.search(port) for port in ports)
                or switches and all(GATEWAY_PORT_RE.search(port) for port in ports)
                # A pair of switches has one VTEP address, and a service one address on each of its servers.
                or (switches and len(found) == 2 or not any(switch for _, _, switch in found.values()))
                and all(PAIR_PORT_RE.search(port) for port in ports)):
            continue
        issues.append({'severity': 'error', 'kind': 'duplicate-address', 'message': 'one address on %d devices: %s%s' % (
            len(found), ', '.join(what for what, _, _ in list(found.values())[:4]), ' ...' if len(found) > 4 else '')})
    # A pool stands in a plan beside the networks that are cut out of it. Two VLANs do not lie in each other.
    vlans = sorted({(str(record.get('vrf') or '').lower(), net.version, net): record for net, record in subnets
                    if net and record.get('vlan')}.items(), key=lambda item: item[0])
    around = None
    for (vrf, version, net), record in vlans:
        if around and around[0][:2] == (vrf, version) and net.subnet_of(around[0][2]):
            if str(around[1]['vlan']) != str(record['vlan']):
                issues.append({'severity': 'warning', 'kind': 'subnet-overlap', 'message': 'VLAN %s (%s) lies in VLAN %s (%s)' % (
                    record['vlan'], net, around[1]['vlan'], around[0][2])})
        else:
            around = (vrf, version, net), record
    return issues


def validate_ipam(data):
    require_ipam_structure(data)
    issues = []
    seen = {}
    ip_owner = {}
    same = ai_generate.device_identity(data)
    addressed = {same(record.get('hostname') or record.get('device')) for record in data.get('fabric', []) if record.get('mgmt_ip')}
    for record in data.get('fabric', []):
        host = str(record.get('hostname') or record.get('device') or '').strip()
        if not host:
            continue
        key = ai_generate._host_key(host)
        mgmt_ip = str(record.get('mgmt_ip') or '').strip()
        if not mgmt_ip:
            if same(host) in addressed:
                continue
            addressed.add(same(host))
            issues.append({'severity': 'warning', 'kind': 'missing-mgmt-ip',
                           'message': '%s has no mgmt_ip (record is skipped by the devices.yaml generator)' % host})
            continue
        try:
            address_key = str(ipaddress.ip_address(mgmt_ip))
        except ValueError:
            issues.append({'severity': 'error', 'kind': 'invalid-mgmt-ip',
                           'message': '%s has an invalid mgmt_ip: %s' % (host, mgmt_ip)})
            continue
        # A sheet without a Role column ('') does not contradict one that has it.
        role = ai_generate._design_role(record.get('role'))
        if role:
            role = ai_generate._switch_role(record.get('role'), host)
        if key in seen:
            previous_ip, previous_role = seen[key]
            if previous_ip != address_key:
                issues.append({'severity': 'error', 'kind': 'conflicting-mgmt-ip',
                               'message': 'Conflicting management addresses for %s: %s and %s'
                               % (host, previous_ip, address_key)})
            elif previous_role != role and '' not in (previous_role, role):
                issues.append({'severity': 'error', 'kind': 'conflicting-role',
                               'message': 'Conflicting roles for %s: %s and %s'
                               % (host, previous_role, role)})
            else:
                issues.append({'severity': 'warning', 'kind': 'duplicate-record',
                               'message': 'duplicate fabric record for %s' % host})
                if not previous_role:
                    seen[key] = previous_ip, role
        else:
            seen[key] = address_key, role
        owner = ip_owner.get(address_key)
        if owner and ai_generate._host_key(owner) != key:
            issues.append({'severity': 'error', 'kind': 'duplicate-mgmt-ip',
                           'message': 'mgmt_ip %s is assigned to both %s and %s' % (mgmt_ip, owner, host)})
        else:
            ip_owner[address_key] = host
    issues += address_issues(data)
    counts = {
        'total_records': sum(len(data.get(kind, [])) for kind in ('subnets', 'hosts', 'fabric', 'l3_links')),
        'subnets': len(data.get('subnets', [])),
        'hosts': len(data.get('hosts', [])),
        'fabric': len(data.get('fabric', [])),
        'l3_links': len(data.get('l3_links', [])),
    }
    order = {'error': 0, 'warning': 1, 'info': 2}
    issues.sort(key=lambda i: order.get(i['severity'], 3))
    return {'issues': issues, 'counts': counts, 'warnings': list(data.get('warnings', []))}


def _load_active(kind):
    wrapper, version = load_version(kind, '')
    if not wrapper:
        fail('no active %s design (activate one first)' % kind)
    return (public_design(kind, wrapper) if kind == 'p2p' else wrapper.get('data') or {}), version


def _apply_request():
    body = read_body_bytes()
    payload = parse_json_body(body) if body else {}
    return payload if isinstance(payload, dict) else {}


def _design_inputs(design, warnings=None, *, include_ports=True):
    """Resolve device labels first, then live identity and interface aliases
    with the same snapshot of display-aliases.json.
    Only a missing file or an empty map means no translation."""
    from setup_safety import load_aliases, SetupSafetyError
    try:
        data, _ = load_aliases(os.path.join(WEB_ROOT, 'display-aliases.json'))
    except (OSError, SetupSafetyError) as exc:
        fail(f'Could not read display-aliases.json. Correct it before generating topology. {exc}')

    used_devices = {str(row.get(side + '_name') or '').strip().lower()
                    for row in ai_p2p._records_of(design) for side in ('source', 'dest')}

    def reverse(mapping, devices=False):
        out = {}
        ambiguous = {}
        for real, label in (mapping or {}).items():
            if real and label:
                key = str(label).strip().lower()
                name = str(real).strip()
                if key in out and out[key] != name and (not devices or out[key].lower() != name.lower()):
                    ambiguous.setdefault(key, {out[key]}).add(name)
                out[key] = name
        used_ports = set()
        if ambiguous and not devices:
            live = ai_p2p.design_live_ports(live_ports, device_aliases)
            port_name = ai_generate.port_namer(design, live, ai_p2p.resolve_port_map(design, live))
            for row in ai_p2p._records_of(design):
                if row.get('unresolved'):
                    continue
                for side in ('source', 'dest'):
                    used_ports.add(port_name(row.get(side + '_name'), row.get(side + '_port')).lower())
        for key in sorted(ambiguous):
            if devices and key in used_devices:
                fail('Ambiguous display name "%s" maps to multiple devices. '
                     'Use a unique label before generating topology.' % key)
            if not devices and key in used_ports:
                fail('Ambiguous interface label "%s" maps to multiple ports (%s). '
                     'Use a unique label before generating topology.'
                     % (key, ', '.join(sorted(ambiguous[key]))))
            del out[key]
        return out

    device_aliases = reverse(data.get('devices'), devices=True)
    if not include_ports:
        return device_aliases, {}, None
    live_ports = _live_ports(used_devices, device_aliases, warnings)
    return device_aliases, reverse(data.get('interfaces')), live_ports


def _live_ports(used_devices, device_aliases, warnings):
    """Keep distinct managed hosts separate even before the first LLDP run.

    Only the LLDP sidecar supplies interfaces. Independent owners of a short
    and a qualified name in one inventory supply identity alone. Do not mix
    spelling variants from different sources or the synthetic IPAM aliases.
    """
    ports = ai_p2p.load_live_ports(
        os.path.join(NFA_DIR, 'lldp-results', 'lldp_neighbors.json'), warnings=warnings) or {}
    names = {device_aliases.get(name, name).lower() for name in used_devices}
    if not any('.' in name and name.split('.', 1)[0] in names for name in names):
        return ports or None

    known = {name.lower() for name in ports}

    def distinguish(owners):
        for name in owners:
            short, dot, _ = name.partition('.')
            if dot and short in owners:
                for host in (name, short):
                    if host not in known:
                        ports[host] = ()
                        known.add(host)

    wrapper, _ = load_version('ipam')
    fabric = ((wrapper or {}).get('data') or {}).get('fabric') or []
    distinguish({str(row.get('hostname') or row.get('device') or '').strip().lower()
                 for row in fabric})
    text, _ = read_devices_text()
    if text:
        try:
            _, managed = ai_generate._parse_existing_devices(text)
        except ValueError as exc:
            fail(str(exc))
        distinguish({row['hostname'].lower() for row in managed})
    return ports or None


def read_generation_base(target):
    if target == DEVICES_FILE:
        args = ['read-devices', '--managed-root', NFA_DIR, '--inventory-lock', INVENTORY_LOCK]
    else:
        args = ['read-text', '--managed-root', WEB_ROOT, '--managed-root', NFA_DIR]
    result, error = run_setup_safety(args + ['--target', target,
                                             '--direct-write-state-dir', DIRECT_WRITE_STATE_DIR])
    if not result or not result.get('success') or not result.get('revision'):
        fail(error or (result or {}).get('error') or 'Unable to read current configuration')
    return result['content'], result['revision']


def finish_generation(target, content, revision, save_args, **preview_fields):
    # The user approves both the candidate and the revision it would replace.
    token = content_token(json.dumps([target, revision, content], ensure_ascii=False))
    name = os.path.basename(target)
    if (QS_MODE or 'preview') == 'preview':
        ok(preview=content, token=token, target=name, **preview_fields)
    if QS_MODE != 'apply':
        fail('mode must be preview or apply')
    if _apply_request().get('confirm') != token:
        fail('confirm token missing or stale; re-preview before applying', token=token)
    request = json.dumps({'content': content, 'expected_revision': revision})
    result, error = run_setup_safety(save_args + ['--request-json', '--target', target,
                                                  '--direct-write-state-dir', DIRECT_WRITE_STATE_DIR], request)
    if result and result.get('conflict'):
        fail('configuration changed during apply; re-preview before applying', token=token)
    if not result or not result.get('success'):
        fail(error or (result or {}).get('error') or f'failed to save {name}')
    warning = result.get('warning')
    ok(target=name, revision=result.get('revision'),
       message=f'{name} saved (previous version backed up to .bak)' + (f'. {warning}' if warning else ''))


def unknown_switches(content):
    """What to say about the switches of a topology.dot that devices.yaml does not have, '' for none."""
    text, _ = read_devices_text()
    try:
        _, managed = ai_generate._parse_existing_devices(text)
    except ValueError:
        return ''
    known = {name for row in managed for name in (row['hostname'].casefold(), row['hostname'].casefold().split('.', 1)[0])}
    plan = {}
    for name, port in re.findall(r'"([^"]+)":"([^"]+)"', content):
        if ai_generate._SWITCH_PORT_RE.match(port):
            plan.setdefault(name.casefold(), name)
    missing = [name for key, name in plan.items() if key not in known and key.split('.', 1)[0] not in known]
    if not missing or not managed:      # a server without an inventory: that step comes next
        return ''
    missing.sort(key=ai_generate._natural_key)
    return ('%s in devices.yaml: %s%s. NFA does not read them, and checks a cable of theirs only from its other end. '
            'If they have other names there, enter the names of the plan as display aliases.' % (
                'No switch of the plan is' if len(missing) == len(plan) else '%d of the %d switches in the plan are not' % (len(missing), len(plan)),
                ', '.join(missing[:6]), ' and %d more' % (len(missing) - 6) if len(missing) > 6 else ''))


def cables_left_behind(current, content):
    """(cables of the present topology.dot that the new one does not have, all it has)"""
    folder = os.path.dirname(TOPOLOGY_EDGES)
    if folder and folder not in sys.path:
        sys.path.insert(0, folder)
    try:
        from topology_edges import parse_topology_text
        present, new = ({frozenset(((edge.left_device.casefold(), edge.left_port), (edge.right_device.casefold(), edge.right_port)))
                         for edge in parse_topology_text(text, validate_semantics=False)} for text in (current, content))
    except (ImportError, ValueError):       # an empty or broken file: nothing to compare with
        return 0, 0
    return len(present - new), len(present)


def action_generate_topology():
    # Default mirrors the UI default: the expected topology NFA validates is
    # the Ethernet switch fabric; hosts/IB come in via an explicit scope.
    scope = QS_SCOPE or 'sw-to-sw'
    if scope not in ai_generate.TOPOLOGY_SCOPES:
        fail("scope must be one of: %s" % ", ".join(ai_generate.TOPOLOGY_SCOPES))
    include_mgmt = QS_MGMT in ('1', 'true', 'yes', 'on')
    data, version = _load_active('p2p')
    port_warnings = []
    device_aliases, port_aliases, live_ports = _design_inputs(data, port_warnings)
    # The IPAM fabric sheet is the authoritative switch list for the sw-to-sw
    # scope (storage appliances may name their NICs swp-style and would fool
    # the port-form fallback heuristic). Optional: absent IPAM design degrades
    # to the heuristic.
    switch_names = set()
    switch_count = 0
    if scope == 'sw-to-sw':
        try:
            ipam_wrapper, _ipam_ver = load_version('ipam', '')
            if ipam_wrapper:
                switch_names = ai_generate.switch_names_from_ipam(
                    ipam_wrapper.get('data') or {})
                switch_count = ai_generate.switch_count_from_ipam(
                    ipam_wrapper.get('data') or {})
        except SystemExit:
            raise
        except Exception:
            switch_names = set()
    left_out, unnamed, unread = {}, [], []
    try:
        content = ai_generate.p2p_to_topology_dot(
            data, device_aliases=device_aliases, port_aliases=port_aliases,
            scope=scope, include_mgmt=include_mgmt,
            switch_names=switch_names or None, live_ports=live_ports, left_out=left_out, unnamed=unnamed, unread=unread)
    except ValueError as exc:
        fail(str(exc))
    if unnamed:
        port_warnings.append(ai_generate.unnamed_links(unnamed) + '.')
    port_warnings += unread
    if left_out:
        # A tab called only Leaf, Spine or SU counts as InfiniBand as well.
        sheets = sorted(left_out, key=left_out.get, reverse=True)
        port_warnings.append(
            '%d links%s are left out because their tab counts as InfiniBand: %s%s. '
            'Choose Full fabric to include them.' % (
                sum(left_out.values()), ' between switches' if scope == 'sw-to-sw' else '',
                ', '.join("'%s'" % sheet for sheet in sheets[:3]),
                ' and %d more' % (len(sheets) - 3) if len(sheets) > 3 else ''))
    unlisted = set()
    if switch_names:
        # Without the address plan the names and ports alone say which device is a switch.
        every = ai_generate.p2p_to_topology_dot(
            data, device_aliases=device_aliases, port_aliases=port_aliases,
            scope=scope, include_mgmt=include_mgmt, live_ports=live_ports)
        lost = {line for line in every.splitlines() if ' -- ' in line} - set(content.splitlines())
        unlisted = {name for line in lost for name in re.findall(r'"([^"]+)":', line) if name.lower() not in switch_names}
        if unlisted:
            port_warnings.append(
                '%d links are left out, because the IP allocation in use does not have these as switches (not listed, or with a role NFA does not know): %s%s.' % (
                    len(lost), ', '.join(sorted(unlisted, key=ai_generate._natural_key)[:6]), ' and %d more' % (len(unlisted) - 6) if len(unlisted) > 6 else ''))
    if ' -- ' not in content:
        fail(' '.join(['No links resolved for this topology scope.']
                      + (port_warnings[-1:] if left_out or unnamed or unlisted else ['Check the P2P design and scope before applying.'])))
    port_warnings += [unknown for unknown in [unknown_switches(content)] if unknown]
    current, revision = read_generation_base(TOPOLOGY_FILE)
    # A plan that holds only a new rack would take the place of that of the whole fabric
    dropped, present = cables_left_behind(current, content)
    if dropped:
        port_warnings.append('%d of the %d cables that topology.dot has now are not in this plan. NFA will not check them any more.' % (dropped, present))
    stats = {'edges': content.count(' -- '), 'dropped': dropped, 'present': present, 'source_version': version,
             'scope': scope, 'include_mgmt': include_mgmt,
             'switch_source': ('ipam (%d switches)' % switch_count
                               if switch_names else 'heuristic')}
    args = ['save-topology', '--managed-root', WEB_ROOT, '--managed-root', NFA_DIR]
    if os.path.exists(TOPOLOGY_EDGES):
        args += ['--topology-parser', TOPOLOGY_EDGES]
    finish_generation(TOPOLOGY_FILE, content, revision, args, stats=stats,
                      source_version=version, warnings=port_warnings)


def _ansible_inventory_roles():
    """({device: group}, file name, '') of the Ansible inventory NFA is set up
    with: inventory/inventory.ini, else inventory/hosts. ({}, '', '') without
    one that can be read. A file without an INI section is no INI inventory
    (inventory/hosts may hold a YAML one): it gives no role and is not named
    as the source of the roles, ({}, '', file name)."""
    ansible_dir = (ANSIBLE_DIR or '').strip()
    if not ansible_dir or ansible_dir.lower() == 'none':
        return {}, '', ''
    for name in ('inventory.ini', 'hosts'):
        path = os.path.join(ansible_dir, 'inventory', name)
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as handle:
                text = handle.read(4 * 1024 * 1024)
        except OSError:
            continue
        if not any(line.lstrip().startswith('[') for line in text.splitlines()):
            return {}, '', name
        return ai_generate.ansible_inventory_roles(text), name, ''
    return {}, '', ''


def action_generate_devices():
    # The role of a device is its group in the Ansible inventory; where that
    # lists it in no group, the Role of the IPAM design; without one, what
    # its name tells. 'ipam' leaves the inventory out.
    wanted = QS_ROLES or 'ansible'
    if wanted not in ('ansible', 'ipam'):
        fail('roles must be one of: ansible, ipam')
    data, version = _load_active('ipam')
    require_ipam_structure(data)
    existing, revision = read_generation_base(DEVICES_FILE)
    groups, inventory, not_ini = _ansible_inventory_roles() if wanted == 'ansible' else ({}, '', '')
    try:
        result = ai_generate.ipam_to_devices_yaml(data, existing_yaml=existing, roles=groups)
    except ValueError as exc:
        fail(str(exc))
    addressed = [r for r in data.get('fabric', []) if r.get('mgmt_ip')]
    if not result['roles']['devices'] and addressed:
        roles = sorted({str(r.get('role') or 'none') for r in addressed})
        fail('None of the %d devices with a management IP counts as a switch. NFA knows one by a word in its role or its name: '
             'spine, leaf, border, edge, core, tor, firewall, access, switch, oob or mgmt. The roles of this design: %s.' % (
                 len(addressed), ', '.join(roles[:8])))
    if not result['roles']['devices']:
        fail('No switch with a management IP in the active IPAM design. Check the design before applying.')
    roles = dict(result['roles'], wanted=wanted, inventory=inventory)
    if not_ini:
        # The page says which file it is that gave no role, and why.
        roles['not_ini'] = not_ini
    args = ['save-devices', '--parser', PARSE_DEVICES, '--managed-root', NFA_DIR, '--web-root', WEB_ROOT,
            '--inventory-lock', INVENTORY_LOCK]
    finish_generation(DEVICES_FILE, result['yaml'], revision, args, diff=result['diff'],
                      skipped=result['skipped'], roles=roles, source_version=version)


def action_generate_topology_config():
    data, version = _load_active('ipam')
    p2p_wrapper, _ = load_version('p2p', '')
    p2p_data = public_design('p2p', p2p_wrapper) if p2p_wrapper else None
    # The patterns are for the names generate-topology writes: the live ones.
    content = ai_generate.ipam_to_topology_config_yaml(
        data, p2p=p2p_data, device_aliases=_design_inputs(p2p_data, include_ports=False)[0])
    _, revision = read_generation_base(TOPOLOGY_CONFIG_FILE)
    args = ['save-topology-config', '--managed-root', WEB_ROOT, '--managed-root', NFA_DIR]
    finish_generation(TOPOLOGY_CONFIG_FILE, content, revision, args, source_version=version)


_ACTIONS = {
    'upload': action_upload,
    'list': action_list,
    'activate': action_activate,
    'active-design': action_active_design,
    'device-locations': action_device_locations,
    'location-template': action_location_template,
    'preview-locations': action_preview_locations,
    'delete': action_delete,
    'bootstrap-status': action_bootstrap_status,
    'validate': action_validate,
    'generate-topology': action_generate_topology,
    'generate-devices': action_generate_devices,
    'generate-topology-config': action_generate_topology_config,
}


def main():
    handler = _ACTIONS.get(ACTION)
    if not handler:
        fail('unknown action: %s' % ACTION)
    if ACTION in ('list', 'active-design', 'activate', 'delete'):
        with publication_lock():
            handler()
    else:
        handler()


try:
    main()
except SystemExit:
    raise
except Exception as exc:
    fail('internal error: %s' % exc)
PYTHON_END
