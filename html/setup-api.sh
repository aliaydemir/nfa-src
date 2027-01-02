#!/bin/bash
# setup-api.sh - SSH Setup API (send-key + sudo-fix)
# Backend for SSH Setup modal in assets.html
# Called by nginx fcgiwrap

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

# Admin-only guard (validates session, exits 401/403 if not admin)
source "$(dirname "$0")/auth-guard.sh"
require_admin

# Load allowlisted config data through the fixed, root-owned parser. A missing
# helper is a broken/partial installation; silently using Docker-style defaults
# could make Setup operate on the wrong installation tree.
if [[ ! -x /usr/local/bin/nfa-config ]]; then
    echo "Content-Type: application/json"
    echo ""
    echo '{"success": false, "error": "Required runtime config helper is missing; run install.sh to repair this installation."}'
    exit 0
fi
if ! NFA_CONFIG_ASSIGNMENTS=$(/usr/local/bin/nfa-config --require-config \
    --require-key NFA_DIR --require-key NFA_USER --require-key WEB_ROOT \
    2>/dev/null); then
    echo "Content-Type: application/json"
    echo ""
    echo '{"success": false, "error": "Runtime configuration is missing or unreadable; run install.sh to repair this installation."}'
    exit 0
fi
eval "$NFA_CONFIG_ASSIGNMENTS"

NFA_DIR="${NFA_DIR:-/home/nfa/nfa}"
NFA_USER="${NFA_USER:-nfa}"
WEB_ROOT="${WEB_ROOT:-/var/www/html}"
NFA_PROVISION_STATE_DIR="${NFA_PROVISION_STATE_DIR:-/var/lib/nfa/provision-state}"
NFA_DIRECT_WRITE_STATE_DIR="${NFA_DIRECT_WRITE_STATE_DIR:-$NFA_PROVISION_STATE_DIR/config-write-journals}"
SETUP_SAFETY="$(dirname "$0")/setup_safety.py"

# ─── Fast path: raw tarball upload (Setup → Update → Offline). The request body IS the file
# (application/octet-stream), so stream stdin straight to disk in big chunks. The generic
# byte-wise JSON reader below would be far too slow and would corrupt binary data. The
# destination is a unique server-created /tmp file; the action comes via the query string.
# Retire abandoned uploads from interrupted browser sessions without touching
# arbitrary /tmp files or a package currently moving through a normal update.
find /tmp -maxdepth 1 -type f -uid "$(id -u)" \
    -name 'nfa-upload-src.*.tar.gz' -mmin +1440 -delete 2>/dev/null || true
case "$QUERY_STRING" in
  *action=upload-src*)
    echo "Content-Type: application/json"
    echo "Cache-Control: no-store"
    echo "X-Content-Type-Options: nosniff"
    echo ""
    if [ "$REQUEST_METHOD" != "POST" ]; then echo '{"success": false, "error": "POST required"}'; exit 0; fi
    umask 027
    UP_DEST=$(mktemp /tmp/nfa-upload-src.XXXXXX.tar.gz) || {
        echo '{"success": false, "error": "Could not create a private upload buffer"}'
        exit 0
    }
    MAX_UPLOAD_BYTES=536870912
    if [ -n "$CONTENT_LENGTH" ]; then
        if ! [[ "$CONTENT_LENGTH" =~ ^[0-9]+$ ]] || [ "${#CONTENT_LENGTH}" -gt 12 ]; then
            rm -f "$UP_DEST" 2>/dev/null
            echo '{"success": false, "error": "Invalid Content-Length"}'
            exit 0
        fi
        UP_LENGTH=$((10#$CONTENT_LENGTH))
        if [ "$UP_LENGTH" -le 0 ] || [ "$UP_LENGTH" -gt "$MAX_UPLOAD_BYTES" ]; then
            rm -f "$UP_DEST" 2>/dev/null
            echo '{"success": false, "error": "Offline source upload must be between 1 byte and 512 MiB"}'
            exit 0
        fi
        head -c "$UP_LENGTH" > "$UP_DEST" 2>/dev/null
        UP_READ=$(wc -c < "$UP_DEST" 2>/dev/null | tr -d ' ')
        if [ "${UP_READ:-0}" -ne "$UP_LENGTH" ]; then
            rm -f "$UP_DEST" 2>/dev/null
            echo '{"success": false, "error": "Offline source upload was truncated"}'
            exit 0
        fi
    else
        head -c $((MAX_UPLOAD_BYTES + 1)) > "$UP_DEST" 2>/dev/null
    fi
    chgrp www-data "$UP_DEST" 2>/dev/null || true
    chmod 640 "$UP_DEST" 2>/dev/null
    UP_SZ=$(wc -c < "$UP_DEST" 2>/dev/null | tr -d ' ')
    UP_MAGIC=$(od -An -tx1 -N2 "$UP_DEST" 2>/dev/null | tr -d ' \n')
    if [ "${UP_SZ:-0}" -gt "$MAX_UPLOAD_BYTES" ] 2>/dev/null; then
        rm -f "$UP_DEST" 2>/dev/null
        echo '{"success": false, "error": "Offline source upload exceeds 512 MiB"}'
    elif [ "${UP_SZ:-0}" -gt 0 ] 2>/dev/null && [ "$UP_MAGIC" = "1f8b" ]; then
        echo "{\"success\": true, \"path\": \"$UP_DEST\", \"size\": ${UP_SZ}}"
    else
        rm -f "$UP_DEST" 2>/dev/null
        echo "{\"success\": false, \"error\": \"Upload is not a valid .tar.gz (gzip) file.\"}"
    fi
    exit 0
    ;;
esac

# Output JSON header
echo "Content-Type: application/json"
echo "Cache-Control: no-store"
echo "X-Content-Type-Options: nosniff"
echo ""

# Only accept POST
if [ "$REQUEST_METHOD" != "POST" ]; then
    echo '{"success": false, "error": "POST method required"}'
    exit 0
fi

# Spool JSON privately instead of exporting it.  Environment export hits ARG_MAX
# for backup bundles and exposes passwords/keys through the process environment.
umask 077
POST_DATA_FILE=$(mktemp /tmp/nfa-setup-request.XXXXXX) || {
    echo '{"success": false, "error": "Could not create a private request buffer"}'
    exit 0
}
trap 'rm -f "$POST_DATA_FILE"' EXIT
# A 32 MiB portable bundle expands to about 43 MiB in base64 JSON.
MAX_JSON_BYTES=67108864
if [ -n "$CONTENT_LENGTH" ]; then
    if ! [[ "$CONTENT_LENGTH" =~ ^[0-9]+$ ]] || [ "${#CONTENT_LENGTH}" -gt 10 ]; then
        echo '{"success": false, "error": "Invalid Content-Length"}'
        exit 0
    fi
    CONTENT_LENGTH_NUM=$((10#$CONTENT_LENGTH))
    if [ "$CONTENT_LENGTH_NUM" -gt "$MAX_JSON_BYTES" ]; then
        echo '{"success": false, "error": "JSON request exceeds the 64 MiB limit"}'
        exit 0
    fi
    if ! head -c "$CONTENT_LENGTH_NUM" > "$POST_DATA_FILE" 2>/dev/null; then
        echo '{"success": false, "error": "The request could not be saved on the server. Is its disk full?"}'
        exit 0
    fi
    READ_SIZE=$(wc -c < "$POST_DATA_FILE" 2>/dev/null | tr -d ' ')
    if [ "${READ_SIZE:-0}" -ne "$CONTENT_LENGTH_NUM" ]; then
        echo '{"success": false, "error": "JSON request body was truncated"}'
        exit 0
    fi
else
    head -c $((MAX_JSON_BYTES + 1)) > "$POST_DATA_FILE" 2>/dev/null
    READ_SIZE=$(wc -c < "$POST_DATA_FILE" 2>/dev/null | tr -d ' ')
    if [ "${READ_SIZE:-0}" -gt "$MAX_JSON_BYTES" ]; then
        echo '{"success": false, "error": "JSON request exceeds the 64 MiB limit"}'
        exit 0
    fi
fi

# Export for Python
export NFA_DIR NFA_USER WEB_ROOT NFA_PROVISION_STATE_DIR
export NFA_DIRECT_WRITE_STATE_DIR POST_DATA_FILE SETUP_SAFETY

python3 << 'PYTHON'
import json
import sys
import os
import subprocess
import re
import shlex
import fcntl
import stat
import tempfile
import hashlib
import importlib.util
import random
import time
import uuid
import grp
import pwd
import threading
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed

CRON_VALIDATOR = '/usr/local/bin/nfa-config'
BACKUP_IMPORT_HELPER = '/usr/local/libexec/nfa-backup-import.py'
UNINSTALL_WEB_HELPER = '/usr/local/libexec/nfa-uninstall-web.py'
LIFECYCLE_LOCK_FILE = '/etc/nfa.lifecycle.lock'
UNINSTALL_ACTIVE_MARKER = '/run/nfa-uninstall.active'
SETUP_SAFETY = os.environ.get('SETUP_SAFETY', '')
_CONFIG_LOCK_HANDLE = None
_INVENTORY_LOCK_HANDLE = None
_SSH_KEY_LOCK_HANDLE = None
_BMC_LOCK_CONTEXT = None


def _emit_uncaught_json(exc_type, exc, tb):
    """Last-resort guard: the bash header already emitted the JSON Content-Type,
    so any exception that escapes an action handler would otherwise reach the
    browser as HTTP 200 with an empty body (an opaque JSON-parse failure in the
    UI). Convert it to a JSON error instead. SystemExit is never routed here, so
    the normal `print(...); sys.exit(0)` per-action path is unaffected."""
    try:
        sys.stdout.write(json.dumps({
            'success': False,
            'error': 'Setup request failed: ' + (str(exc) or exc_type.__name__)[:300],
        }))
        sys.stdout.flush()
    except Exception:
        pass


sys.excepthook = _emit_uncaught_json

def load_setup_safety():
    """Load the helper shipped beside this CGI (pure validation/read helpers)."""
    if not SETUP_SAFETY or not os.path.isfile(SETUP_SAFETY):
        raise RuntimeError('Setup safety helper is missing; run install.sh to repair this installation.')
    spec = importlib.util.spec_from_file_location('nfa_setup_safety', SETUP_SAFETY)
    if spec is None or spec.loader is None:
        raise RuntimeError('Setup safety helper could not be loaded.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def service_atomic_write(command, target, content, *, expected_revision=None, parser=None):
    """Run the common validator/durable writer as the target-file owner."""
    argv = [SETUP_SAFETY, command, '--target', target]
    for root in (os.environ.get('NFA_DIR'), os.environ.get('WEB_ROOT')):
        if root:
            argv.extend(['--managed-root', root])
    state_dir = os.environ.get('NFA_DIRECT_WRITE_STATE_DIR')
    if state_dir:
        argv.extend(['--direct-write-state-dir', state_dir])
    if parser:
        argv.extend(['--parser', parser])
    if expected_revision is not None:
        argv.extend(['--expected-revision', expected_revision])
    try:
        result = subprocess.run(
            ['sudo', '-n', '-H', '-u', os.environ.get('NFA_USER', 'nfa'),
             '/usr/bin/bash', '-c', 'exec python3 "$@"', '--'] + argv,
            input=content, capture_output=True, text=True, timeout=30,
        )
    except Exception as exc:
        return {'success': False, 'error': 'Atomic write failed: ' + str(exc)[:300]}
    try:
        response = json.loads(result.stdout)
    except Exception:
        detail = (result.stderr or result.stdout or 'helper returned no result').strip()
        return {'success': False, 'error': 'Atomic write failed: ' + detail[:300]}
    return response

def service_safe_read(target):
    """Recover a retained direct-mount journal and return one locked snapshot."""
    argv = [SETUP_SAFETY, 'read-text', '--target', target]
    for root in (os.environ.get('NFA_DIR'), os.environ.get('WEB_ROOT')):
        if root:
            argv.extend(['--managed-root', root])
    state_dir = os.environ.get('NFA_DIRECT_WRITE_STATE_DIR')
    if state_dir:
        argv.extend(['--direct-write-state-dir', state_dir])
    try:
        result = subprocess.run(
            ['sudo', '-n', '-H', '-u', os.environ.get('NFA_USER', 'nfa'),
             '/usr/bin/bash', '-c', 'exec python3 "$@"', '--'] + argv,
            capture_output=True, text=True, timeout=30,
        )
    except Exception as exc:
        return {'success': False, 'error': 'Safe read failed: ' + str(exc)[:300]}
    try:
        return json.loads(result.stdout)
    except Exception:
        detail = (result.stderr or result.stdout or 'helper returned no result').strip()
        return {'success': False, 'error': 'Safe read failed: ' + detail[:300]}

def parse_completion_log(content):
    """Return cleaned log and the real exit status recorded by a detached runner."""
    content = re.sub(r'\x1b\[[0-9;]*m', '', content)    # colors, which a page shows as "[0;36m"
    job_matches = list(re.finditer(r'(?m)^__NFA_JOB__:([a-f0-9]{32})\s*$', content))
    log_job_id = job_matches[-1].group(1) if job_matches else None
    matches = list(re.finditer(r'(?m)^__NFA_DONE__(?::(-?[0-9]+))?\s*$', content))
    if not matches:
        display = re.sub(r'(?m)^__NFA_JOB__:[a-f0-9]{32}\s*\n?', '', content).rstrip()
        return display, False, None, False, log_job_id
    raw_code = matches[-1].group(1)
    exit_code = int(raw_code) if raw_code is not None else None
    display = re.sub(r'(?m)^__NFA_DONE__(?::(?:-?[0-9]+)?)?\s*\n?', '', content)
    display = re.sub(r'(?m)^__NFA_JOB__:[a-f0-9]{32}\s*\n?', '', display).rstrip()
    return display, True, exit_code, exit_code == 0, log_job_id

def update_web_unhealthy(display, exit_code):
    # Exit 69 may also come from another command in the detached job.
    return (exit_code == 69 and
            'NFA files installed. The authentication API is unavailable.' in display.splitlines())

def load_backup_import_helper(module_name):
    """Load only the installer-owned helper, never a service-tree module."""
    try:
        metadata = os.lstat(BACKUP_IMPORT_HELPER)
        parent = os.lstat(os.path.dirname(BACKUP_IMPORT_HELPER))
    except OSError as exc:
        raise RuntimeError(
            'Backup helper is missing; run install.sh to repair this installation.'
        ) from exc
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_gid != 0 or stat.S_IMODE(metadata.st_mode) != 0o755
            or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
            or parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        raise RuntimeError(
            'Backup helper ownership/mode is unsafe; run install.sh to repair this installation.'
        )
    spec = importlib.util.spec_from_file_location(module_name, BACKUP_IMPORT_HELPER)
    if spec is None or spec.loader is None:
        raise RuntimeError('Backup helper could not be loaded.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def call_uninstall_web_helper(command, payload, *, timeout):
    """Call the fixed root-owned uninstall gateway with bounded JSON on stdin."""
    if command not in ('preview', 'start', 'status'):
        return {'success': False, 'error': 'Unsupported uninstall gateway action'}
    try:
        metadata = os.lstat(UNINSTALL_WEB_HELPER)
        parent = os.lstat(os.path.dirname(UNINSTALL_WEB_HELPER))
    except OSError:
        return {
            'success': False,
            'error': 'Uninstall helper is missing; run install.sh to repair this installation.',
        }
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_gid != 0 or stat.S_IMODE(metadata.st_mode) != 0o755
            or not stat.S_ISDIR(parent.st_mode) or parent.st_uid != 0
            or parent.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        return {
            'success': False,
            'error': 'Uninstall helper ownership or permissions are unsafe; run install.sh to repair this installation.',
        }
    try:
        raw_payload = json.dumps(payload, separators=(',', ':'), ensure_ascii=True)
    except (TypeError, ValueError):
        return {'success': False, 'error': 'Uninstall request could not be encoded'}
    if len(raw_payload.encode('utf-8')) > 16384:
        return {'success': False, 'error': 'Uninstall request is too large'}
    try:
        result = subprocess.run(
            ['sudo', '-n', UNINSTALL_WEB_HELPER, command],
            input=raw_payload, capture_output=True, text=True, timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {'success': False, 'error': 'Uninstall gateway timed out'}
    except Exception as exc:
        return {'success': False, 'error': 'Uninstall gateway failed: ' + str(exc)[:200]}
    if len(result.stdout.encode('utf-8', errors='replace')) > 262144:
        return {'success': False, 'error': 'Uninstall gateway returned too much data'}
    try:
        response = json.loads(result.stdout)
    except (TypeError, json.JSONDecodeError):
        detail = (result.stderr or result.stdout or 'no response').strip()
        return {'success': False, 'error': 'Uninstall gateway failed: ' + detail[:300]}
    if not isinstance(response, dict):
        return {'success': False, 'error': 'Uninstall gateway returned an invalid response'}
    if result.returncode != 0 and response.get('success') is not False:
        return {'success': False, 'error': 'Uninstall gateway exited unexpectedly'}
    return response

@contextmanager
def setup_job_start_guard():
    """Serialize run/update reservations against an accepted uninstall."""
    if os.path.exists('/.dockerenv'):
        yield
        return
    try:
        metadata = os.lstat(LIFECYCLE_LOCK_FILE)
    except OSError as exc:
        raise RuntimeError(
            'Lifecycle lock is missing; run install.sh to repair this installation.'
        ) from exc
    try:
        web_gid = grp.getgrnam('www-data').gr_gid
    except KeyError as exc:
        raise RuntimeError('Required www-data group is unavailable') from exc
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_gid != web_gid or stat.S_IMODE(metadata.st_mode) != 0o660
            or metadata.st_nlink != 1):
        raise RuntimeError('Lifecycle lock has unsafe ownership or permissions')
    flags = os.O_RDWR | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(LIFECYCLE_LOCK_FILE, flags)
    try:
        opened = os.fstat(descriptor)
        if ((opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino)
                or not stat.S_ISREG(opened.st_mode)):
            raise RuntimeError('Lifecycle lock changed while opening')
        deadline = time.monotonic() + 3.0
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        'Another NFA install, update or uninstall lifecycle operation is active'
                    ) from exc
                time.sleep(0.05)
        if os.path.lexists(UNINSTALL_ACTIVE_MARKER):
            marker = os.lstat(UNINSTALL_ACTIVE_MARKER)
            if (not stat.S_ISREG(marker.st_mode) or marker.st_uid != 0
                    or marker.st_gid != 0 or stat.S_IMODE(marker.st_mode) != 0o644
                    or marker.st_nlink != 1 or marker.st_size > 128):
                raise RuntimeError('Uninstall lifecycle marker is unsafe; inspect the host')
            raise RuntimeError('An NFA uninstall is already scheduled or running')
        # The uninstaller removes its fixed gateway while holding this same
        # lock. A request that was already waiting on the now-unlinked lock
        # must still fail after the marker is retired; it may not launch work
        # against a dismantled installation.
        try:
            helper = os.lstat(UNINSTALL_WEB_HELPER)
        except OSError as exc:
            raise RuntimeError('NFA uninstall/install lifecycle is no longer available') from exc
        if (not stat.S_ISREG(helper.st_mode) or helper.st_uid != 0
                or helper.st_gid != 0 or stat.S_IMODE(helper.st_mode) != 0o755
                or helper.st_nlink != 1):
            raise RuntimeError('NFA lifecycle helper has unsafe ownership or permissions')
        yield
    finally:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

def ensure_configuration_lock():
    """Serialize all /etc/nfa.conf + cron transactions in this CGI."""
    global _CONFIG_LOCK_HANDLE
    if _CONFIG_LOCK_HANDLE is not None:
        return
    path = '/etc/nfa.conf.lock'
    try:
        metadata = os.lstat(path)
    except OSError as exc:
        raise RuntimeError('Global configuration lock is missing; run install.sh to repair this installation.') from exc
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_mode & stat.S_IWOTH):
        raise RuntimeError('Global configuration lock has unsafe ownership, type, or permissions.')
    flags = os.O_RDWR | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags)
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
        os.close(descriptor)
        raise RuntimeError('Global configuration lock changed while opening.')
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    _CONFIG_LOCK_HANDLE = os.fdopen(descriptor, 'r+')

def ensure_inventory_lock():
    """Serialize backup snapshots/restores with Provision inventory writers."""
    global _INVENTORY_LOCK_HANDLE
    if _INVENTORY_LOCK_HANDLE is not None:
        return
    path = os.path.join(os.environ.get('WEB_ROOT', '/var/www/html'), '.inventory.lock')
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_CLOEXEC', 0)
    flags |= getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags, 0o664)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & stat.S_IWOTH:
            raise RuntimeError('Inventory lock has unsafe type or permissions.')
        # umask 077 (set before this heredoc) strips the group bits at O_CREAT,
        # so a lock we created ourselves would be 0600 and lock out the service
        # user (member of the www-data group) on the devices.yaml side. Floor the
        # group bits back on when we own the inode, mirroring provision-api.sh.
        if metadata.st_uid == os.geteuid() and (stat.S_IMODE(metadata.st_mode) & 0o660) != 0o660:
            os.fchmod(descriptor, stat.S_IMODE(metadata.st_mode) | 0o660)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
    except Exception:
        os.close(descriptor)
        raise
    _INVENTORY_LOCK_HANDLE = os.fdopen(descriptor, 'r+')

def ensure_backup_locks():
    """Use the shared global -> inventory -> BMC order for config bundles."""
    global _BMC_LOCK_CONTEXT
    ensure_configuration_lock()
    ensure_inventory_lock()
    if _BMC_LOCK_CONTEXT is None:
        import atexit
        helper = load_backup_import_helper('nfa_backup_lock_tools')
        context = helper.bmc_configuration_lock(nfa_dir)
        context.__enter__()
        _BMC_LOCK_CONTEXT = context
        atexit.register(context.__exit__, None, None, None)

def ensure_ssh_key_lock():
    """Lock order is global configuration first, then the SSH-key transaction."""
    global _SSH_KEY_LOCK_HANDLE
    if _SSH_KEY_LOCK_HANDLE is not None:
        return
    ensure_configuration_lock()
    path = '/var/lib/nfa/ssh-key.lock'
    try:
        metadata = os.lstat(path)
    except OSError as exc:
        raise RuntimeError('SSH key lock is missing; run install.sh to repair this installation.') from exc
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0
            or metadata.st_mode & stat.S_IWOTH):
        raise RuntimeError('SSH key lock has unsafe ownership, type, or permissions.')
    flags = os.O_RDWR | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags)
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
        os.close(descriptor)
        raise RuntimeError('SSH key lock changed while opening.')
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    _SSH_KEY_LOCK_HANDLE = os.fdopen(descriptor, 'r+')

def ensure_restore_locks():
    """Restores replace/retire collector SSH keys, and restore_bundle's
    lock-first recovery can replay a retained key transaction before the new
    bundle is even parsed, so backup-import unconditionally extends the shared
    order to config -> inventory -> ssh-key (mirroring a key-bearing export
    and serializing against the fan-outs that hold only the ssh-key lock)."""
    ensure_backup_locks()
    ensure_ssh_key_lock()

def release_configuration_lock():
    """Drop the global configuration lock before a long per-device fan-out.

    The ssh-key lock alone serializes key transactions; keeping the exclusive
    configuration lock across a many-minute SSH fan-out would stall every CGI
    (including login) behind bin/nfa-config's shared flock."""
    global _CONFIG_LOCK_HANDLE
    if _CONFIG_LOCK_HANDLE is None:
        return
    try:
        fcntl.flock(_CONFIG_LOCK_HANDLE.fileno(), fcntl.LOCK_UN)
    finally:
        _CONFIG_LOCK_HANDLE.close()
        _CONFIG_LOCK_HANDLE = None

# The schedule Setup writes for "off": 31 February never comes, so cron keeps a
# valid line that never runs. Every reader of NFA_CRON and GETCONF_CRON (the
# installer, the container start, the backup import) takes it as it stands.
CRON_OFF = '0 0 31 2 *'

# The fabric scan has a one-minute cron of its own and leaves at once while
# its last scan is younger than this many seconds (fabric-scan.sh).
FABRIC_SCAN_INTERVALS = (300, 600, 900, 1800, 3600)


def valid_cron_schedule(schedule):
    if not isinstance(schedule, str):
        return False
    try:
        return subprocess.run(
            [CRON_VALIDATOR, '--validate-cron', schedule],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
        ).returncode == 0
    except Exception:
        return False

def load_devices(devices_yaml):
    """Load devices through the same canonical parser used by collectors."""
    parser_path = os.path.join(os.path.dirname(devices_yaml), 'parse_devices.py')
    if not os.path.isfile(parser_path):
        return None, 'Canonical device parser is missing: ' + parser_path
    try:
        parsed = subprocess.run(
            [sys.executable, parser_path, '--format', 'json', '--file', devices_yaml],
            capture_output=True, text=True, timeout=10,
        )
    except Exception as e:
        return None, str(e)
    if parsed.returncode != 0:
        return None, (parsed.stderr or 'Device inventory is invalid').strip()[:300]
    try:
        records = json.loads(parsed.stdout)
        if not isinstance(records, list) or not records:
            raise ValueError('No devices found in devices.yaml')
        devices = [
            {
                'ip': record['address'],
                'hostname': record['hostname'],
                'username': record['username'],
            }
            for record in records
        ]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as e:
        return None, 'Invalid canonical device data: ' + str(e)
    return devices, None

def known_names(devices_yaml):
    """The real names NFA has met: its inventory, and the devices and ports of the last LLDP scan."""
    devices, ports = {device['hostname'] for device in load_devices(devices_yaml)[0] or []}, set()
    try:
        path = os.path.join(os.path.dirname(devices_yaml), 'lldp-results', 'lldp_neighbors.json')
        with open(path, encoding='utf-8') as handle:
            scan = json.load(handle)
        for section in ('ports', 'neighbors'):
            for device, found in scan[section].items():
                devices.add(device)
                ports.update(found)
        for found in scan['neighbors'].values():
            devices.update(peer['device'] for peer in found.values())
            ports.update(peer['port'] for peer in found.values())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # no scan yet
    return {'devices': sorted(devices), 'interfaces': sorted(ports)}


def select_key_devices(devices, request, devices_yaml):
    """Resolve an explicit selection completely before any key/SSH operation.

    Omitting both fields retains the legacy all-device operation. An empty or
    stale explicit selection must never broaden that operation to all devices.
    """
    fields = [name for name in ('selected_devices', 'retry_devices') if name in request]
    if len(fields) > 1:
        raise ValueError('Use selected_devices or retry_devices, not both')
    if not fields:
        return devices
    field = fields[0]
    values = request[field]
    if not isinstance(values, list) or not values or any(not isinstance(value, str) for value in values):
        raise ValueError(field + ' must be a non-empty list of device addresses')

    addressing_path = os.path.join(os.path.dirname(devices_yaml), 'addressing.py')
    try:
        spec = importlib.util.spec_from_file_location('nfa_setup_addressing', addressing_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as exc:
        raise ValueError('Canonical address helper is unavailable; repair this installation') from exc
    try:
        selected = {module.normalize_address(value, allow_hostname=True) for value in values}
    except ValueError as exc:
        raise ValueError('Invalid ' + field + ': ' + str(exc)) from exc
    known = {device['ip'] for device in devices}
    unknown = sorted(selected - known)
    if unknown:
        raise ValueError('Devices are no longer in the inventory; reload the device list: ' + ', '.join(unknown))
    return [device for device in devices if device['ip'] in selected]

def _as_service(argv, *, input_text=None, timeout=10):
    return subprocess.run(
        ['sudo', '-n', '-u', os.environ.get('NFA_USER', 'nfa')] + argv,
        input=input_text, capture_output=True, text=True, timeout=timeout,
    )

def _read_service_file(path):
    try:
        result = _as_service(['/usr/bin/cat', path], timeout=5)
    except Exception:
        return None
    return result.stdout if result.returncode == 0 else None

def cleanup_uploaded_tarball(path):
    """Delete only a regular upload buffer created by this CGI principal."""
    if not isinstance(path, str) or not re.fullmatch(
            r'/tmp/nfa-upload-src\.[A-Za-z0-9]{6}\.tar\.gz', path):
        return False
    try:
        metadata = os.lstat(path)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid():
            return False
        os.unlink(path)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False

# One marker per kind of job. The NFA update and the NetAgent install have a
# slot and a log each: with one marker for both, the 'done' poll of an update
# that ended long ago deleted the archive a NetAgent install had just been
# handed.
PENDING_UPLOAD_MARKERS = {
    'update': '/tmp/nfa-upload-src.pending',
    'netagent': '/tmp/nfa-upload-src.netagent.pending',
}

def _recorded_pending_upload(kind):
    """(upload buffer, id of the job it was handed to) of the marker of this
    kind of job; ('', '') without one. A marker from before the id has none."""
    try:
        descriptor = os.open(PENDING_UPLOAD_MARKERS[kind],
                             os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    except OSError:
        return '', ''
    try:
        marker = os.fstat(descriptor)
        if not stat.S_ISREG(marker.st_mode) or marker.st_uid != os.geteuid():
            return '', ''
        lines = os.read(descriptor, 4096).decode('ascii', 'replace').split('\n')
    finally:
        os.close(descriptor)
    job = lines[1].strip() if len(lines) > 1 else ''
    return lines[0].strip(), job if re.fullmatch(r'[a-f0-9]{32}', job) else ''

def _pending_upload_lock(kind):
    """An exclusive lock on the marker of this kind of job, held until the
    descriptor that is returned is closed; None when it cannot be had (the
    marker is then handled without it).

    Recording an upload and cleaning up after a job each read the marker
    and then act on what they read. Under one lock a clean-up for the job
    before cannot take away the marker the next job writes meanwhile, which
    left that job's buffer to the 24h sweeper."""
    try:
        flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
        descriptor = os.open(PENDING_UPLOAD_MARKERS[kind] + '.lock', flags, 0o600)
    except OSError:
        return None
    try:
        held = os.fstat(descriptor)
        if not stat.S_ISREG(held.st_mode) or held.st_uid != os.geteuid():
            raise OSError('not a lock of this user')
        fcntl.flock(descriptor, fcntl.LOCK_EX)
    except OSError:
        os.close(descriptor)
        return None
    return descriptor

def record_pending_upload(path, kind='update', job_id=''):
    """Remember an upload buffer so it can be deleted once the job it was
    handed to finishes. The runner executes as the service user and cannot
    unlink this www-data-owned file from sticky /tmp, so the CGI principal
    cleans it up on the 'done' poll of that job's log instead of leaking it
    until the 24h sweeper."""
    if not isinstance(path, str) or not re.fullmatch(
            r'/tmp/nfa-upload-src\.[A-Za-z0-9]{6}\.tar\.gz', path):
        return
    lock = _pending_upload_lock(kind)
    try:
        # A job of this kind has just been started, so the one before it has
        # ended: its buffer, if no poll took it away, goes now.
        previous, _previous_job = _recorded_pending_upload(kind)
        if previous and previous != path:
            cleanup_uploaded_tarball(previous)
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0)
            descriptor = os.open(PENDING_UPLOAD_MARKERS[kind], flags, 0o600)
            try:
                os.write(descriptor, (path + '\n' + (job_id or '') + '\n').encode('ascii'))
            finally:
                os.close(descriptor)
        except OSError:
            pass
    finally:
        if lock is not None:
            os.close(lock)

def cleanup_pending_upload(kind='update', job_id=''):
    """Delete the upload buffer of the job that completed, and of no other.

    `job_id` is the job the log that was read belongs to. A poll that read
    the end of one job can get here after the next job of that kind was
    handed its upload: the marker then names that one, and stays.
    """
    lock = _pending_upload_lock(kind)
    try:
        recorded, recorded_job = _recorded_pending_upload(kind)
        if not recorded or (recorded_job and recorded_job != (job_id or '')):
            return
        cleanup_uploaded_tarball(recorded)
        try:
            os.unlink(PENDING_UPLOAD_MARKERS[kind])
        except OSError:
            pass
    finally:
        if lock is not None:
            os.close(lock)

def _public_key_identity(value):
    parts = (value or '').strip().split()
    return tuple(parts[:2]) if len(parts) >= 2 else None

def validate_ssh_key_pair(private_path):
    """Return the canonical public key only when the private key is usable."""
    try:
        private = _read_service_file(private_path)
        if not private or 'PRIVATE KEY' not in private:
            return None, 'Private key is missing or unreadable'
        derived = _as_service(
            ['/usr/bin/ssh-keygen', '-y', '-f', private_path], timeout=10,
        )
        if 'passphrase' in (derived.stderr or ''):
            return None, ('it has a passphrase, which nobody enters for NFA. Remove it with ssh-keygen -p -f '
                          + private_path + ', or install NFA with an account of its own')
        if 'bad permissions' in (derived.stderr or ''):
            return None, 'others can read it, so ssh refuses it: chmod 600 ' + private_path
        if derived.returncode != 0 or not _public_key_identity(derived.stdout):
            return None, 'ssh-keygen could not validate the private key'
        existing = _read_service_file(private_path + '.pub')
        if existing is None:
            return None, 'Public key is missing'
        if _public_key_identity(existing) != _public_key_identity(derived.stdout):
            return None, 'Public key does not match the collector private key'
        return derived.stdout.strip() + '\n', None
    except Exception as exc:
        return None, str(exc)

def ensure_ssh_key(nfa_user):
    """Return a validated collector public key path, generating only if none exists."""
    ssh_dir = os.path.expanduser(f'~{nfa_user}/.ssh')
    invalid = []
    any_key_material = False
    for key_name in ('id_ed25519', 'id_rsa'):
        private_path = os.path.join(ssh_dir, key_name)
        private = _read_service_file(private_path)
        public = _read_service_file(private_path + '.pub')
        if private is None and public is None:
            continue
        any_key_material = True
        canonical, error = validate_ssh_key_pair(private_path)
        if canonical:
            return private_path + '.pub', False, None
        invalid.append(f'{key_name}: {error}')
    if any_key_material:
        return None, False, ('Collector key material is incomplete or inconsistent; refusing to overwrite it. '
                             + '; '.join(invalid))

    key_path = os.path.join(ssh_dir, 'id_ed25519')
    try:
        made = _as_service(['/usr/bin/mkdir', '-p', ssh_dir], timeout=10)
        if made.returncode != 0:
            return None, False, 'Could not create the collector .ssh directory'
        # ssh-keygen uses exclusive creation.  With no prior key material this is
        # safe, and a concurrent request will simply lose without replacing a key.
        # Under a home with a default access list the key comes out readable by
        # the group, and ssh refuses such a key.
        generated = _as_service(
            ['/usr/bin/bash', '-c', '/usr/bin/ssh-keygen -t ed25519 -N "" -f "$1" && chmod 600 "$1"',
             'nfa', key_path], timeout=15,
        )
        if generated.returncode != 0:
            return None, False, 'ssh-keygen failed: ' + (generated.stderr or '').strip()[:200]
        canonical, error = validate_ssh_key_pair(key_path)
        if not canonical:
            return None, False, 'Generated collector key failed validation: ' + str(error)
        return key_path + '.pub', True, None
    except Exception as exc:
        return None, False, str(exc)

def ssh_failure(stderr, ip):
    """Why ssh did not get in: the last line it wrote. What stands before it is
    a banner of the switch, or what ssh-copy-id is about to do."""
    if 'REMOTE HOST IDENTIFICATION HAS CHANGED' in stderr:
        return ('The host key of this switch has changed. If it was installed again or replaced, '
                f'run as the user {nfa_user} on the NFA host: ssh-keygen -R {ip}')
    lines = [line.strip() for line in stderr.splitlines() if line.strip() and 'ssh-copy-id: INFO: ' not in line]
    return lines[-1].split('ssh-copy-id: ERROR: ')[-1][:200] if lines else ''

class PasswordTries:
    """One switch at a time until one takes the password, and none any more after two refusals.

    A wrong password is a failed login on every switch. Where one server checks it for all of
    them (RADIUS, TACACS+, LDAP), twenty at once locked the account everywhere; each can count
    twice there, and many lock at the fifth. Three that neither take nor refuse it, as when that
    server does not answer, hold the others up no longer.
    """

    NOT_TRIED = ('Not tried: two switches refused this password. Where one server checks it for '
                 'all of them (RADIUS, TACACS+), more tries can lock the account')

    def __init__(self):
        self.turn, self.taken, self.refused, self.unclear = threading.Lock(), False, 0, 0

    def run(self, send, was_refused):
        """The answer of *send*, or None when it may not be tried any more."""
        with self.turn:
            if not self.taken and self.refused >= 2:
                return None
            if not self.taken and self.unclear < 3:
                return self._try(send, was_refused)
        return self._try(send, was_refused)

    def _try(self, send, was_refused):
        try:
            answer = send()
        except Exception:
            self.unclear += 1
            raise
        if answer.returncode == 0:
            self.taken = True
        elif was_refused(answer):
            self.refused += 1
        else:
            self.unclear += 1
        return answer

def setup_device(device, password, ssh_key_path, nfa_user, tries):
    """Run send-key + sudo-fix for a single device. Returns result dict."""
    ip = device['ip']
    username = device['username']
    hostname = device['hostname']
    
    result = {
        'hostname': hostname,
        'ip': ip,
        'username': username,
        'send_key': 'skipped',
        'sudo_fix': 'skipped',
        'send_key_msg': '',
        'sudo_fix_msg': ''
    }
    
    # Step 1: Check if key already works
    priv_key = ssh_key_path[:-4] if ssh_key_path.endswith('.pub') else ssh_key_path
    ssh_base = [
        'sudo', '-n', '-u', nfa_user, 'ssh',
        '-i', priv_key, '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
        '-o', 'ConnectTimeout=5', '-o', 'StrictHostKeyChecking=no',
        '-oLogLevel=ERROR', f'{username}@{ip}',
    ]
    try:
        check = subprocess.run(
            ssh_base + ['true'],
            capture_output=True, text=True, timeout=10
        )
        if check.returncode == 0:
            result['send_key'] = 'already'
            result['send_key_msg'] = 'Key already configured'
        elif ssh_failure(check.stderr, ip).startswith('ssh: '):
            # No connection: "ssh: connect to host ... No route to host".
            # ssh-copy-id would wait for one twice more, and in a new fabric
            # some hundred switches may not stand yet.
            result['send_key'] = 'fail'
            result['send_key_msg'] = ssh_failure(check.stderr, ip)
        else:
            raise Exception('Key not configured')
    except Exception:
        # Key not configured - send it
        try:
            send = tries.run(lambda: subprocess.run(
                ['sudo', '-n', '-u', nfa_user, '/usr/bin/bash', '-c',
                 # A wrong password ends ssh-copy-id before it removes the folder it
                 # makes in ~/.ssh, so that is not the ~/.ssh of the account. No trap for
                 # it: Microsoft Defender takes a shell with one on its command line for a trojan.
                 'IFS= read -r SSHPASS || exit 2; export SSHPASS; d=$(mktemp -d) || exit 2; '
                 'mkdir -m 700 "$d/.ssh" && HOME=$d sshpass -e ssh-copy-id "$@"; rc=$?; rm -rf -- "$d"; exit $rc',
                 '--', '-o', 'StrictHostKeyChecking=no', '-o', 'ConnectTimeout=10',
                 '-o', 'IdentitiesOnly=yes', '-i', ssh_key_path,
                 f'{username}@{ip}'],
                input=password + '\n', capture_output=True, text=True, timeout=30,
            ), lambda answer: answer.returncode == 5)
            if send is None:
                result['send_key'] = 'fail'
                result['send_key_msg'] = tries.NOT_TRIED
            elif send.returncode == 0:
                result['send_key'] = 'ok'
                result['send_key_msg'] = 'Key sent successfully'
            elif send.returncode == 5:
                # sshpass, asked for the password once more. A switch that asks
                # through PAM (TACACS+, RADIUS) gives no reason then.
                result['send_key'] = 'fail'
                result['send_key_msg'] = 'Permission denied: this password was not accepted'
            else:
                result['send_key'] = 'fail'
                result['send_key_msg'] = ssh_failure(send.stderr, ip) or 'ssh-copy-id failed'
        except subprocess.TimeoutExpired:
            result['send_key'] = 'fail'
            result['send_key_msg'] = 'Timeout (30s)'
        except Exception as e:
            result['send_key'] = 'fail'
            result['send_key_msg'] = str(e)[:200]
    
    # Step 2: Setup sudo (only if send-key succeeded or already configured)
    if result['send_key'] in ('ok', 'already'):
        try:
            sudo_check = subprocess.run(
                ssh_base + ['sudo -n true'], capture_output=True, text=True, timeout=15,
            )
            if sudo_check.returncode == 0:
                result['sudo_fix'] = 'ok'
                result['sudo_fix_msg'] = 'Passwordless sudo already configured'
            else:
                # The password and sudoers line are data on stdin.  Neither is
                # interpolated into a local or remote shell command.
                remote = (
                    "sudo -S -p '' /bin/sh -c '"
                    "umask 077; t=$(mktemp /etc/sudoers.d/.10_nfa_collector.XXXXXX) || exit 1; "
                    "cat >\"$t\" || { rm -f \"$t\"; exit 1; }; chmod 440 \"$t\" || exit 1; "
                    "if command -v visudo >/dev/null 2>&1; then visudo -cf \"$t\" >/dev/null || { rm -f \"$t\"; exit 1; }; fi; "
                    "mv -f \"$t\" /etc/sudoers.d/10_nfa_collector'"
                )
                payload = password + '\n' + username + ' ALL=(ALL) NOPASSWD:ALL\n'
                sudo = tries.run(lambda: subprocess.run(
                    ssh_base[:-2] + [f'{username}@{ip}', remote],
                    input=payload, capture_output=True, text=True, timeout=30,
                ), lambda answer: answer.returncode and re.search('try again|incorrect password', answer.stderr or ''))
                verified = subprocess.run(
                    ssh_base + ['sudo -n true'], capture_output=True, text=True, timeout=15,
                ) if sudo and sudo.returncode == 0 else sudo
                if sudo is None:
                    result['sudo_fix'] = 'fail'
                    result['sudo_fix_msg'] = tries.NOT_TRIED
                elif sudo.returncode == 0 and verified.returncode == 0:
                    result['sudo_fix'] = 'ok'
                    result['sudo_fix_msg'] = 'Sudo configured and verified'
                else:
                    result['sudo_fix'] = 'fail'
                    detail = (sudo.stderr or verified.stderr or 'sudo setup failed').strip()
                    result['sudo_fix_msg'] = detail[:200]
        except subprocess.TimeoutExpired:
            result['sudo_fix'] = 'fail'
            result['sudo_fix_msg'] = 'Timeout (30s)'
        except Exception as e:
            result['sudo_fix'] = 'fail'
            result['sudo_fix_msg'] = str(e)[:200]
    else:
        result['sudo_fix'] = 'skipped'
        result['sudo_fix_msg'] = 'Skipped (send-key failed)'
    
    return result

def read_private_request_json():
    path = os.environ.get('POST_DATA_FILE', '')
    if not path:
        raise ValueError('Private request buffer is missing')
    metadata = os.lstat(path)
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) & 0o077):
        raise ValueError('Private request buffer has unsafe metadata')
    flags = os.O_RDONLY | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags)
    opened = os.fstat(descriptor)
    if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
        os.close(descriptor)
        raise ValueError('Private request buffer changed while opening')
    try:
        os.unlink(path)
        with os.fdopen(descriptor, 'rb') as source:
            raw = source.read(67108865)
    except Exception:
        try:
            os.close(descriptor)
        except OSError:
            pass
        raise
    if len(raw) > 67108864:
        raise ValueError('JSON request exceeds the 64 MiB limit')
    def reject_duplicate_keys(pairs):
        result = {}
        seen = {}
        for key, value in pairs:
            folded = key.casefold()
            if folded in seen:
                raise ValueError(
                    'JSON request contains a duplicate key: '
                    + repr(seen[folded]) + ' and ' + repr(key)
                )
            seen[folded] = key
            result[key] = value
        return result
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('Invalid JSON: ' + str(exc)) from exc

# Main
try:
    post_data = read_private_request_json()
except Exception as exc:
    print(json.dumps({'success': False, 'error': str(exc)[:300]}))
    sys.exit(0)
if not isinstance(post_data, dict):
    print(json.dumps({'success': False, 'error': 'JSON request must be an object'}))
    sys.exit(0)

nfa_user = os.environ.get('NFA_USER', 'nfa')
nfa_dir = os.environ.get('NFA_DIR', '/home/nfa/nfa')
web_root = os.environ.get('WEB_ROOT', '/var/www/html')
# Where the Inventory page keeps its design versions (inventory-api.sh).
INVENTORY_STATE_DIR = os.path.join(os.environ.get('AI_STATE_DIR', '/var/lib/nfa/ai'), 'inventory')
config_owner = f'{nfa_user}:www-data'
devices_yaml = os.path.join(nfa_dir, 'devices.yaml')

# /etc/nfa.conf values safe to carry in a portable bundle: the user-defined
# dashboard label plus tunable knobs. Never include OS account/path identity
# (NFA_DIR/USER/SRC, WEB_ROOT, *_DIR, DHCP_*, DISCOVERY_RANGE) or secrets.
NFA_PREF_KEYS = (
    'NFA_HOSTNAME', 'NFA_CRON', 'GETCONF_CRON', 'SCAN_INTERVAL',
    'SKIP_OPTICAL', 'SKIP_L1', 'SKIP_DUPLICATE', 'SKIP_EVPN_MH', 'SKIP_PFC_ECN',
    'SKIP_CONFIG_DRIFT', 'SKIP_ROUTES', 'SKIP_FABRIC_CHECK', 'SKIP_PREDICTIVE',
    'SKIP_ASSETS', 'SKIP_LLDP', 'SKIP_MONITOR', 'SKIP_FABRIC_SCAN', 'SKIP_ALERTS',
    'READ_OPTICS_ON_5_11', 'MONITOR_TIMING', 'MONITOR_MAX_PARALLEL', 'MONITOR_COMMAND_TIMEOUT_SECONDS',
    'PFC_ECN_MAX_PARALLEL',
    'PFC_ECN_COLLECTION_BUDGET_SECONDS', 'PFC_ECN_PORT_TIMEOUT_SECONDS',
    'PFC_ECN_PRIORITY',
    'OPTICAL_COLLECTION_BUDGET_SECONDS', 'OPTICAL_PORT_TIMEOUT_SECONDS',
    'LLDP_MAX_PARALLEL', 'ASSETS_MAX_PARALLEL',
    'GET_CONFIGS_MAX_PARALLEL', 'GET_CONFIGS_SSH_TIMEOUT',
    'SEND_CMD_MAX_PARALLEL', 'TELEMETRY_MAX_PARALLEL',
    'FABRIC_SCAN_MAX_PARALLEL', 'FABRIC_SCAN_MIN_INTERVAL_SECONDS',
    'AUTO_BASE_CONFIG', 'AUTO_ZTP_DISABLE', 'AUTO_SET_HOSTNAME', 'CABLE_CHECK', 'PUBLIC_EXPORTS',
    'TRANSCEIVER_FW_SKIP_MODELS', 'TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY',
    'TRANSCEIVER_FW_MAX_PARALLEL', 'TRANSCEIVER_FW_MIN_INTERVAL', 'TRANSCEIVER_FW_SSH_TIMEOUT',
    'TELEMETRY_ENABLED', 'PROMETHEUS_URL', 'AI_PROVIDER', 'AI_MODEL', 'AI_API_URL', 'OLLAMA_URL',
    'AI_FALLBACK_MODEL', 'AI_CONTEXT_WINDOW_TOKENS',
    'AI_FALLBACK_CONTEXT_WINDOW_TOKENS', 'AI_PROXY_URL', 'AI_SEARCH_MODEL',
    'AI_SEARCH_URL',
)
# What Setup shows where nfa.conf has no line for a setting, as in a new container. A backup
# names these too: what it did not name, a restore left as it had been changed since.
NFA_PREF_DEFAULTS = {
    'NFA_HOSTNAME': 'nfa', 'CABLE_CHECK': 'true', 'PUBLIC_EXPORTS': 'true', 'FABRIC_SCAN_MIN_INTERVAL_SECONDS': '300',
    **dict.fromkeys((key for key in NFA_PREF_KEYS if key.startswith('SKIP_')), 'false'), 'READ_OPTICS_ON_5_11': 'false',
    **dict.fromkeys(('MONITOR_MAX_PARALLEL', 'LLDP_MAX_PARALLEL', 'ASSETS_MAX_PARALLEL', 'GET_CONFIGS_MAX_PARALLEL'), '100'),
    'TRANSCEIVER_FW_SKIP_MODELS': '', 'TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY': 'skip', 'TRANSCEIVER_FW_MAX_PARALLEL': '10',
    'TRANSCEIVER_FW_MIN_INTERVAL': '1800', 'TRANSCEIVER_FW_SSH_TIMEOUT': '300',
}
NFA_HOSTNAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
action = post_data.get('action', 'setup')

def read_conf():
    """Read /etc/nfa.conf into a dict (group-readable by www-data)."""
    ensure_configuration_lock()
    conf = {}
    try:
        with open('/etc/nfa.conf') as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    v = re.sub(r"""^(?:\s+#.*|\s*("[^"]*"|'[^']*'|[^"'#\s](?:[^"']*?\S)??)\s+#.*)""", lambda m: m[1] or "", v)     # a comment behind it
                    conf[re.sub(r'^export\s+', '', k.strip())] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return conf

def install_text_as_root(content, target, temp_name, mode='644', owner='root:root'):
    """Install privileged text through the root-owned atomic bundle helper."""
    ensure_configuration_lock()
    try:
        user_name, group_name = owner.split(':', 1)
        uid = int(user_name) if user_name.isdigit() else pwd.getpwnam(user_name).pw_uid
        gid = int(group_name) if group_name.isdigit() else grp.getgrnam(group_name).gr_gid
        helper = load_backup_import_helper('nfa_root_atomic_write')
        helper._install_bytes_as_root(
            content.encode('utf-8'), target, int(mode, 8), uid, gid,
        )
        return True
    except Exception:
        return False

def write_conf(pairs):
    """Update allowlisted key=value pairs without nested sudo shells.

    Returns True on success, False on failure with /etc/nfa.conf safely
    restored to its original bytes, or None on failure where the rollback ALSO
    failed and the file may now hold the new values (diverged). Callers that
    also mutate a paired artifact (e.g. cron) must not roll that artifact back
    on a None result, or the two would diverge."""
    if not pairs:
        return True
    ensure_configuration_lock()
    try:
        original = open('/etc/nfa.conf').read()
    except Exception:
        return False
    current = original.splitlines()
    keys = set(pairs)
    output = []
    for line in current:
        stripped = line.strip()
        key = re.sub(r'^export\s+', '', stripped.split('=', 1)[0].strip()) if '=' in stripped else ''
        if stripped and not stripped.startswith('#') and key in keys:
            continue
        output.append(line)
    def _fmt_val(v):
        if isinstance(v, bool):
            return 'yes' if v else 'no'
        if isinstance(v, (int, float)):
            return str(v)
        v = str(v)
        # Quoting is this function's job. Strip one layer of literal
        # surrounding double quotes so a pre-quoted caller value (or a value
        # read back from a conf corrupted by one) cannot be quoted twice,
        # which the installer's cron validation then rejects.
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        return '"' + v.replace('"', '\\"') + '"'
    output.extend('%s=%s' % (key, _fmt_val(value)) for key, value in pairs.items())
    if install_text_as_root(
        '\n'.join(output) + '\n', '/etc/nfa.conf', '.nfa.conf.setup.tmp',
        '660', config_owner
    ):
        return True
    # A copy can succeed before a later chmod/chown failure. Restore the exact
    # original bytes before reporting failure so callers get a transaction.
    rolled_back = install_text_as_root(
        original, '/etc/nfa.conf', '.nfa.conf.setup.rollback.tmp',
        '660', config_owner
    )
    return False if rolled_back else None

# Shared error for the None (diverged) write_conf outcome above.
WRITE_CONF_DIVERGED_ERROR = (
    'Failed to write config and automatic rollback also failed; '
    '/etc/nfa.conf may already hold the new values (config state diverged). '
    'Verify it or save these settings again.')

def reserve_background_job(state_dir, kind, log_path):
    """Atomically reserve one service-user job slot and return a unique id."""
    job_id = uuid.uuid4().hex
    active = os.path.join(state_dir, kind + '.active')
    pid_path = os.path.join(state_dir, kind + '.pid')
    script = r'''
set -u
active=$1; pidfile=$2; job=$3; logfile=$4
exec 9>"${active%.active}.start.lock" || exit 76
flock -x 9 || exit 76
if ! mkdir "$active" 2>/dev/null; then
  pid_record=""; pid=""; pid_job=""; pid_start=""; extra=""
  [ -f "$pidfile" ] && IFS= read -r pid_record < "$pidfile"
  read -r first second third extra <<< "$pid_record"
  if [[ "$first" =~ ^[a-f0-9]{32}$ ]] && [[ "$second" =~ ^[1-9][0-9]*$ ]] && [ -z "$extra" ]; then
    pid_job=$first; pid=$second
    [[ "$third" =~ ^[1-9][0-9]*$ ]] && pid_start=$third
  elif [[ "$first" =~ ^[1-9][0-9]*$ ]] && [ -z "$second" ]; then
    pid=$first
  fi
  current_job=$(cat "$active/job_id" 2>/dev/null || true)
  now=$(date +%s); mt=$(stat -c %Y "$active" 2>/dev/null || stat -f %m "$active" 2>/dev/null || echo "$now")
  age=$((now-mt)); [ "$age" -lt 0 ] && age=0
  if [[ "$pid" =~ ^[1-9][0-9]*$ ]] && { [ -z "$pid_job" ] || [ "$pid_job" = "$current_job" ]; } \
     && kill -0 "$pid" 2>/dev/null; then
    if [ -n "$pid_start" ]; then
      current_start=$(awk '{print $22}' "/proc/$pid/stat" 2>/dev/null || true)
      [ "$current_start" = "$pid_start" ] && exit 75
    elif [ "$age" -lt 120 ]; then
      # Legacy one/two-field records have no process generation. Trust them
      # only during the startup grace period so PID reuse cannot block forever.
      exit 75
    fi
  fi
  if [ "$age" -lt 120 ]; then exit 75; fi
  rm -f "$active/job_id" "$active/created" 2>/dev/null || exit 76
  rmdir "$active" 2>/dev/null || exit 76
  mkdir "$active" 2>/dev/null || exit 75
fi
printf '%s\n' "$job" > "$active/job_id" || exit 76
date +%s > "$active/created" || exit 76
printf '%s\n' "$job" > "${active%.active}.last-job" || exit 76
# A delayed in-place update can still have the previous job's log open.
# Publish a fresh inode, so it cannot write a result into this job.
nextlog=$(mktemp "$logfile.XXXXXXXX") || exit 76
if ! printf '__NFA_JOB__:%s\n' "$job" > "$nextlog" || ! mv -fT -- "$nextlog" "$logfile"; then
  rm -f -- "$nextlog"
  exit 76
fi
'''
    result = subprocess.run(
        ['sudo', '-n', '-u', nfa_user, '/usr/bin/bash', '-c', script,
         '--', active, pid_path, job_id, log_path],
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode == 0:
        return job_id, None
    if result.returncode == 75:
        return None, f'Another {kind} job is already active'
    release_background_job(state_dir, kind, job_id)
    return None, f'Could not reserve the {kind} job slot: ' + (result.stderr or '').strip()[:160]

def release_background_job(state_dir, kind, expected_job_id=None):
    if expected_job_id is None:
        return
    active = os.path.join(state_dir, kind + '.active')
    pid_path = os.path.join(state_dir, kind + '.pid')
    subprocess.run(
         ['sudo', '-n', '-u', nfa_user, '/usr/bin/bash', '-c',
         'exec 9>"${1%.active}.start.lock" || exit 1; flock -x 9 || exit 1; '
         # A launcher may have stopped between mkdir and writing job_id.
         # Under the launch lock accept only an empty directory or known
         # partial writes from this launcher. Never follow a link or remove
         # unknown entries, even after the grace period.
         'if [ -z "$3" ]; then '
         '  [ -d "$1" ] && [ ! -L "$1" ] && [ ! -L "$2" ] || exit 0; '
         # Only a known interrupted job_id write permits an orphan PID.
         # Recheck it under the launcher lock. Keep live and unknown records.
         '  if [ -e "$2" ]; then '
         '    [ -f "$1/job_id" ] && [ ! -s "$1/job_id" ] && [ -f "$2" ] || exit 0; '
         '    [ "$(wc -c < "$2")" -le 96 ] || exit 0; '
         '    if [ -s "$2" ]; then '
         '      record=$(cat "$2") || exit 0; '
         '      [[ "$record" =~ ^[a-f0-9]{32}[[:blank:]]+([1-9][0-9]{0,8})([[:blank:]]+[1-9][0-9]*)?$ ]] || exit 0; '
         '      pid=${BASH_REMATCH[1]}; '
         '      if [ -d "/proc/$pid" ] || kill -0 "$pid" 2>/dev/null; then exit 0; fi; '
         '    fi; '
         '  fi; '
         '  mt=$(stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null) || exit 0; '
         '  [[ "$mt" =~ ^[0-9]+$ ]] && (( $(date +%s) - mt >= 120 )) || exit 0; '
         '  shopt -s nullglob dotglob; '
         '  for f in "$1"/*; do '
         '    [ -f "$f" ] && [ ! -L "$f" ] || exit 0; '
         '    case "${f##*/}" in '
         '      job_id) [ ! -s "$f" ] || exit 0 ;; '
         '      created) if [ -s "$f" ]; then '
         '        ts=$(head -c 32 "$f") || exit 0; '
         '        [[ "$ts" =~ ^[1-9][0-9]{0,10}$ ]] && (( $(date +%s) - ts >= 120 )) || exit 0; '
         '      fi ;; '
         '      *) exit 0 ;; '
         '    esac; '
         '  done; '
         '  rm -f "$2" "$1/job_id" "$1/created" 2>/dev/null || exit 0; '
         '  rmdir "$1" 2>/dev/null || true; exit 0; fi; '
         'current=$(cat "$1/job_id" 2>/dev/null || true); '
         'if [ "$current" = "$3" ]; then '
         'rm -f "$1/job_id" "$1/created" "$2" 2>/dev/null; rmdir "$1" 2>/dev/null || true; fi',
         '--', active, pid_path, expected_job_id or ''],
        capture_output=True, text=True, timeout=10,
    )

def background_job_status(state_dir, kind, raw_done, log_job_id):
    """Return job status and retire detached-launch reservations that went stale."""
    active = os.path.join(state_dir, kind + '.active')
    pid_path = os.path.join(state_dir, kind + '.pid')
    active_exists = os.path.isdir(active)
    active_job_id = (_read_service_file(os.path.join(active, 'job_id')) or '').strip()
    last_job_id = (_read_service_file(os.path.join(state_dir, kind + '.last-job')) or '').strip()
    job_id = active_job_id if active_exists else last_job_id
    pid_text = (_read_service_file(pid_path) or '').strip()
    pid_job_id = None
    pid_value = ''
    pid_start = None
    pid_match = re.fullmatch(
        r'([a-f0-9]{32})\s+([1-9][0-9]*)(?:\s+([1-9][0-9]*))?',
        pid_text,
    )
    if pid_match:
        pid_job_id, pid_value, pid_start = pid_match.groups()
    elif re.fullmatch(r'[1-9][0-9]*', pid_text):
        # Compatibility with reservations created before job IDs were stored.
        pid_value = pid_text
    pid_recorded = bool(pid_value)
    if pid_job_id and job_id and pid_job_id != job_id:
        pid_recorded = False
    done = load_setup_safety().completion_belongs_to_job(
        raw_done=raw_done, log_job_id=log_job_id,
        known_job_id=job_id or None, active_exists=active_exists,
    )
    age = 0
    if active_exists:
        created_text = (_read_service_file(os.path.join(active, 'created')) or '').strip()
        try:
            age = max(0, time.time() - int(created_text))
        except (TypeError, ValueError):
            try:
                age = max(0, time.time() - os.stat(active).st_mtime)
            except OSError:
                age = 121
    process_alive = False
    if pid_recorded:
        try:
            os.kill(int(pid_value), 0)
            kill_alive = True
        except PermissionError:
            kill_alive = True
        except ProcessLookupError:
            kill_alive = False
        if kill_alive and pid_start is not None:
            try:
                raw_stat = open(f'/proc/{pid_value}/stat', encoding='ascii').read(4096)
                stat_fields = raw_stat.rsplit(') ', 1)[1].split()
                current_start = stat_fields[19]
            except (OSError, IndexError, UnicodeError):
                current_start = None
            process_alive = current_start == pid_start
        elif kill_alive:
            # A legacy PID-only record cannot distinguish a reused PID. Keep
            # only the same bounded grace used by reservation recovery.
            process_alive = active_exists and age < 120
    decision = load_setup_safety().classify_background_job(
        done=done, process_alive=process_alive,
        active_exists=active_exists, age_seconds=age,
    )
    if job_id and done and (active_exists or pid_recorded):
        release_background_job(state_dir, kind, job_id)
    elif decision['stale_reservation'] and (job_id or not pid_text or (pid_job_id and not process_alive)):
        release_background_job(state_dir, kind, job_id or '')
    return {'running': decision['running'], 'pid_recorded': pid_recorded,
            'job_id': job_id or None,
            'stale_reservation': decision['stale_reservation'], 'done': done}

def follow_job(state_dir, kind, log_path):
    """The log of a job of this page and its state.

    A job writes its last line and then frees its place. A page that asked
    between the two, the log read before the one and the place looked at after
    the other, called a job that had just ended well interrupted. A third look
    is for a very short job that follows at once.
    """
    pid_recorded = False
    for _ in range(3):
        content = ''
        try:
            r = subprocess.run(['sudo', '-u', nfa_user, 'cat', log_path],
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                content = r.stdout
        except Exception:
            pass
        display, raw_done, exit_code, ok, log_job_id = parse_completion_log(content)
        status = background_job_status(state_dir, kind, raw_done, log_job_id)
        if status['done'] or status['running']:
            break
        # The look that finds a killed job also clears its PID away.
        pid_recorded = status['pid_recorded'] = status['pid_recorded'] or pid_recorded
    return display, exit_code, ok, log_job_id, status

def active_setup_job_names():
    """Return active collector/update/NetAgent jobs that must not race an uninstall."""
    state_dir = os.path.join(os.path.expanduser('~' + nfa_user), '.nfa-state')
    jobs = (
        ('run', os.path.join(nfa_dir, '.run.log')),
        ('update', os.path.join(state_dir, 'update.log')),
        ('netagent', os.path.join(state_dir, 'netagent.log')),
    )
    active = []
    for kind, log_path in jobs:
        content = _read_service_file(log_path) or ''
        _display, raw_done, _exit_code, _ok, log_job_id = parse_completion_log(content)
        status = background_job_status(state_dir, kind, raw_done, log_job_id)
        if status['running']:
            active.append(kind)
    return active

def validated_uninstall_request(*, start=False):
    """Copy only the fixed uninstall schema; reject extras and type coercion."""
    allowed_top = {'action', 'options', 'acknowledgements'}
    if start:
        allowed_top.update({
            'preview_token', 'preview_fingerprint', 'confirmation', 'request_id',
        })
    unknown_top = set(post_data) - allowed_top
    if unknown_top:
        raise ValueError('Unsupported uninstall request field: ' + sorted(unknown_top)[0])

    options = post_data.get('options')
    option_names = {
        'keep_data', 'remove_source', 'remove_nginx', 'remove_dhcp', 'remove_docker',
    }
    if not isinstance(options, dict) or set(options) != option_names:
        raise ValueError('Uninstall options must contain exactly the supported fields')
    if any(not isinstance(options[name], bool) for name in option_names):
        raise ValueError('Every uninstall option must be true or false')

    acknowledgements = post_data.get('acknowledgements', {})
    acknowledgement_names = {'ack_disconnect', 'ack_data_loss', 'ack_shared_services'}
    if (not isinstance(acknowledgements, dict)
            or set(acknowledgements) != acknowledgement_names
            or any(not isinstance(value, bool) for value in acknowledgements.values())):
        raise ValueError('Uninstall acknowledgements are invalid')
    acknowledgements = {name: acknowledgements[name] for name in acknowledgement_names}

    payload = {'options': dict(options), 'acknowledgements': acknowledgements}
    if not start:
        return payload

    confirmation = post_data.get('confirmation')
    if confirmation != 'UNINSTALL':
        raise ValueError('Type UNINSTALL exactly to confirm')
    if not acknowledgements['ack_disconnect']:
        raise ValueError('The management-disconnect acknowledgement is required')
    if ((not options['keep_data'] or options['remove_source'])
            and not acknowledgements['ack_data_loss']):
        raise ValueError('The permanent data-loss acknowledgement is required')
    if (any(options[name] for name in ('remove_nginx', 'remove_dhcp', 'remove_docker'))
            and not acknowledgements['ack_shared_services']):
        raise ValueError('The shared-service removal acknowledgement is required')

    token = post_data.get('preview_token')
    fingerprint = post_data.get('preview_fingerprint', '')
    request_id = post_data.get('request_id')
    if not isinstance(token, str) or not re.fullmatch(r'[a-f0-9]{64}', token):
        raise ValueError('A valid dry-run preview token is required')
    if (not isinstance(fingerprint, str)
            or not re.fullmatch(r'[a-f0-9]{64}', fingerprint)):
        raise ValueError('The preview fingerprint is invalid')
    if (not isinstance(request_id, str)
            or not re.fullmatch(r'[a-f0-9]{32}', request_id)):
        raise ValueError('The uninstall request ID is invalid')
    payload.update({
        'preview_token': token,
        'preview_fingerprint': fingerprint,
        'confirmation': confirmation,
        'request_id': request_id,
    })
    return payload

# ─── Actions: Native uninstall Danger Zone (root-owned fixed gateway) ───
if action in ('uninstall-preview', 'uninstall-start'):
    if os.path.exists('/.dockerenv'):
        response = {
            'success': False,
            'docker': True,
            'error': ('Docker deployment: uninstall NFA from the Docker host with '
                      'docker compose down and remove the host deployment files there.'),
        }
        if action == 'uninstall-start':
            response['accepted'] = False
        print(json.dumps(response))
        sys.exit(0)
    try:
        payload = validated_uninstall_request(start=action == 'uninstall-start')
        conflicts = active_setup_job_names()
    except Exception as exc:
        response = {'success': False, 'error': str(exc)[:300]}
        if action == 'uninstall-start':
            response['accepted'] = False
        print(json.dumps(response))
        sys.exit(0)
    if conflicts:
        response = {
            'success': False,
            'conflict': True,
            'error': 'Cannot uninstall while Setup jobs are active: ' + ', '.join(conflicts),
        }
        if action == 'uninstall-start':
            response['accepted'] = False
        print(json.dumps(response))
        sys.exit(0)
    command = 'start' if action == 'uninstall-start' else 'preview'
    response = call_uninstall_web_helper(
        command, payload, timeout=30 if command == 'start' else 180,
    )
    print(json.dumps(response))
    sys.exit(0)

if action == 'uninstall-status':
    if set(post_data) != {'action', 'job_id'}:
        print(json.dumps({'success': False, 'error': 'Uninstall status request is invalid'}))
        sys.exit(0)
    job_id = post_data.get('job_id')
    if (not isinstance(job_id, str)
            or not re.fullmatch(r'[a-f0-9]{32}', job_id)):
        print(json.dumps({'success': False, 'error': 'Uninstall job ID is invalid'}))
        sys.exit(0)
    response = call_uninstall_web_helper('status', {'job_id': job_id}, timeout=20)
    print(json.dumps(response))
    sys.exit(0)

# ─── Actions: Read/write display-only P2P and field aliases ───
if action == 'get-aliases':
    alias_file = os.path.join(web_root, 'display-aliases.json')
    try:
        snapshot = service_safe_read(alias_file)
        if not snapshot.get('success'):
            raise RuntimeError(snapshot.get('error', 'safe read failed'))
        safety = load_setup_safety()
        if snapshot.get('exists'):
            value = safety.parse_json_no_duplicate_keys(
                snapshot.get('content', ''), 'display-aliases.json'
            )
            aliases = safety.normalize_aliases(value, editor_read=True)
        else:
            aliases = {'interfaces': {}, 'devices': {}}
        revision = snapshot['revision']
        print(json.dumps({'success': True, 'aliases': aliases, 'revision': revision,
                          'known': known_names(devices_yaml)}))
    except Exception as exc:
        print(json.dumps({'success': False, 'error': 'Cannot load display aliases: ' + str(exc)[:300]}))
    sys.exit(0)

if action == 'set-aliases':
    alias_file = os.path.join(web_root, 'display-aliases.json')
    raw_aliases = post_data.get('aliases')
    if raw_aliases is None:
        raw_aliases = {
            'interfaces': post_data.get('interfaces', {}),
            'devices': post_data.get('devices', {}),
        }
    expected = post_data.get('expected_revision', post_data.get('revision'))
    if expected is not None and not isinstance(expected, str):
        print(json.dumps({'success': False, 'error': 'revision must be a string'}))
        sys.exit(0)
    try:
        safety = load_setup_safety()
        aliases, rendered = safety.aliases_text(raw_aliases)
    except Exception as exc:
        print(json.dumps({'success': False, 'error': str(exc)[:300]}))
        sys.exit(0)
    response = service_atomic_write(
        'save-aliases', alias_file, rendered, expected_revision=expected,
    )
    if response.get('success'):
        response['aliases'] = aliases
        response['message'] = (
            'Display aliases saved through a journaled legacy direct-file mount'
            if response.get('atomic') is False else 'Display aliases saved successfully'
        )
    print(json.dumps(response))
    sys.exit(0)

# ─── Action: Save existing private key ───
if action == 'save-key':
    # This legacy endpoint used to overwrite the live private key before it had
    # been validated.  Setup no longer calls it; key import is handled by the
    # staged/rollback-capable Provision key API.  Fail closed so old clients
    # cannot reintroduce the destructive path.
    print(json.dumps({
        'success': False,
        'deprecated': True,
        'error': 'Legacy direct key import is disabled. Use Setup → SSH Keys → Import, which validates and stages the key before replacement.'
    }))
    sys.exit(0)

# ─── Action: Export the collector PRIVATE key (back up / migrate NFA to another host) ───
if action == 'get-private-key':
    try:
        ensure_ssh_key_lock()
    except Exception as exc:
        print(json.dumps({'success': False, 'error': str(exc)}))
        sys.exit(0)
    private_key = ''
    key_file = ''
    for key_name in ('id_ed25519', 'id_rsa'):
        p = os.path.expanduser(f'~{nfa_user}/.ssh/{key_name}')
        try:
            canonical, pair_error = validate_ssh_key_pair(p)
            candidate = _read_service_file(p)
            if canonical and candidate:
                private_key = candidate
                key_file = p
                break
        except Exception:
            pass
    if private_key:
        print(json.dumps({'success': True, 'private_key': private_key, 'key_file': key_file}))
    else:
        print(json.dumps({'success': False, 'error': f'No private key found for {nfa_user}'}))
    sys.exit(0)

# ─── Action: List devices eligible for SSH-key operations (no device contact) ───
if action == 'list-key-devices':
    all_devices, load_error = load_devices(devices_yaml)
    # On the first day there is none yet: the page has a sentence for that, and it is no error.
    if load_error and not load_error.endswith('No devices found'):
        print(json.dumps({'success': False, 'error': load_error}))
    else:
        print(json.dumps({'success': True, 'devices': all_devices or []}))
    sys.exit(0)

# ─── Action: Verify which devices already trust the collector key (no password) ───
if action == 'verify':
    try:
        ensure_ssh_key_lock()
    except Exception as exc:
        print(json.dumps({'success': False, 'error': str(exc)}))
        sys.exit(0)
    all_devices, load_error = load_devices(devices_yaml)
    if load_error:
        print(json.dumps({'success': False, 'error': load_error}))
        sys.exit(0)
    try:
        all_devices = select_key_devices(all_devices, post_data, devices_yaml)
    except ValueError as exc:
        print(json.dumps({'success': False, 'error': str(exc)}))
        sys.exit(0)
    ssh_key_path, key_generated, key_error = ensure_ssh_key(nfa_user)
    if key_error:
        print(json.dumps({'success': False, 'error': 'SSH key error: ' + key_error}))
        sys.exit(0)
    private_key_path = ssh_key_path[:-4] if ssh_key_path.endswith('.pub') else ssh_key_path
    public_key, pair_error = validate_ssh_key_pair(private_key_path)
    if pair_error:
        print(json.dumps({'success': False, 'error': 'SSH key error: ' + pair_error}))
        sys.exit(0)

    def verify_device(device):
        ip = device['ip']
        username = device['username']
        res = {'hostname': device['hostname'], 'ip': ip, 'username': username,
               'trusted': False, 'msg': '', 'sudo_ok': False, 'sudo_msg': ''}
        base = ['sudo', '-n', '-u', nfa_user, 'ssh', '-i', private_key_path,
                '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
                '-o', 'ConnectTimeout=5', '-o', 'StrictHostKeyChecking=no',
                '-o', 'LogLevel=ERROR', f'{username}@{ip}']
        try:
            chk = subprocess.run(
                base + ['true'],
                capture_output=True, text=True, timeout=10
            )
            if chk.returncode == 0:
                res['trusted'] = True
                res['msg'] = 'Key trusted'
                sudo_check = subprocess.run(
                    base + ['sudo -n true'], capture_output=True, text=True, timeout=10,
                )
                if sudo_check.returncode == 0:
                    res['sudo_ok'] = True
                    res['sudo_msg'] = 'Passwordless sudo ready'
                else:
                    res['sudo_msg'] = 'Key works, but passwordless sudo is not ready'
            else:
                reason = ssh_failure(chk.stderr, ip)
                res['msg'] = ('Key not accepted (needs distribution)'
                              if not reason or 'Permission denied' in reason else reason)
                res['sudo_msg'] = 'Sudo not checked because key authentication failed'
        except subprocess.TimeoutExpired:
            res['msg'] = 'Timeout (10s)'
            res['sudo_msg'] = 'Sudo not checked'
        except Exception as e:
            res['msg'] = str(e)[:120]
            res['sudo_msg'] = 'Sudo not checked'
        return res

    # Key material is resolved; the ssh-key lock alone covers the fan-out.
    release_configuration_lock()
    results = []
    with ThreadPoolExecutor(max_workers=20) as executor:
        futures = {executor.submit(verify_device, d): d for d in all_devices}
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as e:
                d = futures[future]
                results.append({'hostname': d['hostname'], 'ip': d['ip'], 'username': d['username'],
                                'trusted': False, 'msg': str(e)[:120],
                                'sudo_ok': False, 'sudo_msg': 'Sudo not checked'})
    results.sort(key=lambda r: r['hostname'])

    trusted = sum(1 for r in results if r['trusted'])
    sudo_ok = sum(1 for r in results if r['sudo_ok'])
    print(json.dumps({'success': True, 'total': len(results), 'trusted': trusted,
                      'sudo_ok': sudo_ok, 'ready': sudo_ok,
                      'key_generated': key_generated,
                      'public_key': public_key.strip(), 'results': results}))
    sys.exit(0)

# ─── Action: Run the full NFA pipeline verbosely (nfa -) into a log we can tail ───
if action == 'run':
    log_path = os.path.join(nfa_dir, '.run.log')
    state_dir = os.path.join(os.path.expanduser('~' + nfa_user), '.nfa-state')
    subprocess.run(['sudo', '-n', '-u', nfa_user, '/usr/bin/mkdir', '-p', state_dir],
                   capture_output=True, text=True, timeout=10)
    try:
        with setup_job_start_guard():
            job_id, job_error = reserve_background_job(state_dir, 'run', log_path)
    except Exception as exc:
        print(json.dumps({'success': False, 'conflict': True,
                          'error': 'Could not reserve the NFA run: ' + str(exc)[:200]}))
        sys.exit(0)
    if job_error:
        print(json.dumps({'success': False, 'conflict': True, 'error': job_error}))
        sys.exit(0)
    pid_path = os.path.join(state_dir, 'run.pid')
    active_path = os.path.join(state_dir, 'run.active')
    start_lock_path = os.path.join(state_dir, 'run.start.lock')
    cleanup = (
        f'rc=$?; exec 8>{shlex.quote(start_lock_path)}; '
        f'if flock -x 8; then current=$(cat {shlex.quote(os.path.join(active_path, "job_id"))} 2>/dev/null || true); '
        f'if [ "$current" = {shlex.quote(job_id)} ]; then rm -f {shlex.quote(pid_path)} '
        f'{shlex.quote(os.path.join(active_path, "job_id"))} {shlex.quote(os.path.join(active_path, "created"))}; '
        f'rmdir {shlex.quote(active_path)} 2>/dev/null || true; fi; fi; trap - EXIT; exit "$rc"'
    )
    runner = (
        f'JOB_ID={shlex.quote(job_id)}; START_TIME=$(awk \'{{print $22}}\' "/proc/$$/stat" 2>/dev/null || true); '
        f'if [[ "$START_TIME" =~ ^[1-9][0-9]*$ ]]; then printf "%s %s %s\\n" "$JOB_ID" "$$" "$START_TIME"; '
        f'else printf "%s %s\\n" "$JOB_ID" "$$"; fi > {shlex.quote(pid_path)}; '
        f'trap {shlex.quote(cleanup)} EXIT; '
        f'cd {shlex.quote(nfa_dir)} || {{ echo "ERROR: NFA directory is unavailable" >> {shlex.quote(log_path)}; '
        f'printf "__NFA_DONE__:10\\n" >> {shlex.quote(log_path)}; exit 10; }}; '
        # Wait up to 300s for the shared pipeline lock, matching the cron entry
        # install.sh renders (install.sh render_nfa_cron_file). Without this a
        # manual run collides with the minute-interval fabric-scan/collection,
        # defaults to a non-blocking flock, and exits 75 as a spurious failure.
        f'NFA_MONITOR_LOCK_WAIT_SECONDS=300 /usr/local/bin/nfa - >> {shlex.quote(log_path)} 2>&1; '
        f'rc=$?; printf "__NFA_DONE__:%s\\n" "$rc" >> {shlex.quote(log_path)}; '
        f'exit "$rc"'
    )
    # From a file, as the updates. Microsoft Defender takes a detached shell
    # with this trap on its command line for a trojan and kills it.
    script_path = os.path.join(state_dir, 'run-run.sh')
    try:
        staged = subprocess.run(['sudo', '-u', nfa_user, 'tee', script_path],
                                input=runner + '\n', capture_output=True, text=True, timeout=10)
        if staged.returncode != 0:
            release_background_job(state_dir, 'run', job_id)
            print(json.dumps({'success': False, 'error': 'Could not stage the NFA run script'}))
            sys.exit(0)
        launch = f'nohup setsid /bin/bash {shlex.quote(script_path)} >/dev/null 2>&1 &'
        launcher = subprocess.Popen(['sudo', '-u', nfa_user, 'bash', '-c', launch],
                                    start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            launcher_rc = launcher.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            launcher_rc = None
        if launcher_rc not in (None, 0):
            release_background_job(state_dir, 'run', job_id)
            print(json.dumps({'success': False, 'error': 'Detached NFA launch failed immediately'}))
            sys.exit(0)
        print(json.dumps({'success': True, 'message': 'NFA run started', 'job_id': job_id}))
    except Exception as e:
        release_background_job(state_dir, 'run', job_id)
        print(json.dumps({'success': False, 'error': str(e)}))
    sys.exit(0)

# ─── Action: Tail the run log started by action=run ───
if action == 'run-log':
    log_path = os.path.join(nfa_dir, '.run.log')
    state_dir = os.path.join(os.path.expanduser('~' + nfa_user), '.nfa-state')
    pid_path = os.path.join(state_dir, 'run.pid')
    active_path = os.path.join(state_dir, 'run.active')
    display, exit_code, ok, log_job_id, status = follow_job(
        state_dir, 'run', log_path)
    print(json.dumps({'success': True, 'done': status['done'],
                      'ok': ok and status['done'],
                      'running': status['running'],
                      'pid_recorded': status['pid_recorded'],
                      'job_id': status['job_id'],
                      'stale_reservation': status['stale_reservation'],
                      'exit_code': exit_code if status['done'] else None,
                      'log': display}))
    sys.exit(0)

# The web pages save in the Ansible project as this account.
PROJECT_FOLDERS = ('.', 'inventory', 'inventory/host_vars', 'inventory/group_vars/all', 'backups')


def can_write_project(path):
    inner = [os.path.join(path, name) for name in PROJECT_FOLDERS]
    return os.path.isdir(path) and all(
        os.access(folder, os.R_OK | os.W_OK | os.X_OK) for folder in inner if os.path.isdir(folder))


def closed_project(path):
    """What keeps the pages and the playbooks out of the project, with the command that changes it."""
    try:
        owner = pwd.getpwuid(os.stat(path).st_uid).pw_name
    except KeyError:
        owner = 'root'

    def cannot_write(who, what, account):
        # Only its owner can open it, who may not be able to read the home of NFA
        command = f'sudo -u {owner} bash -s {shlex.quote(path)} {account} < {nfa_dir}/open-project.sh'
        if os.path.exists('/usr/local/share/nfa/image-level'):     # the container has no ACLs
            command = f'chown -R {account}:www-data {shlex.quote(path)} (as root in the container)'
        return f'{who} cannot write to this directory: {what}. This opens it: {command}'
    closed = [] if can_write_project(path) else [cannot_write('the web service', 'the pages cannot save', 'www-data')]
    # Playbooks run as the account NFA runs as
    who, what = f'the account {nfa_user}', 'Generate, Diff and Deploy cannot run'
    # What this service owns goes to that account before each run
    found = as_nfa_user('cd -- "$1" || { echo closed; exit; }; web=$2; shift 2; for d; do '
                        '[[ ! -d $d || ( -r $d && -w $d && -x $d ) || $(stat -c %U "$d") == "$web" ]] || exit; done; echo open',
                        path, pwd.getpwuid(os.getuid()).pw_name, *PROJECT_FOLDERS).strip()
    if found == 'closed':
        closed.append(f'{who} cannot enter this directory or a folder above it: {what}')
    elif found != 'open':
        closed.append(cannot_write(who, what, nfa_user))
    return closed


def as_nfa_user(script, *arguments):
    """Run a bash script as the account NFA runs as; its output, '' when it failed."""
    try:
        result = subprocess.run(['sudo', '-n', '-H', '-u', nfa_user, '/usr/bin/bash', '-c', script, 'nfa', *arguments],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        return result.stdout if result.returncode == 0 else ''
    except Exception:
        return ''


# ─── Action: Ansible integration status (current dir, enabled?, auto-detected candidates) ───
if action == 'get-ansible':
    conf = read_conf()
    raw = conf.get('ANSIBLE_DIR', '')
    editor_raw = conf.get('EDITOR_ROOT', raw)
    disabled = (raw == '' or raw == 'NoNe')
    path = '' if disabled else raw
    warnings = []
    exists = bool(path) and os.path.isdir(path) and os.path.isdir(os.path.join(path, 'inventory'))
    inventory_file = ''
    if exists:
        for candidate in ('inventory.ini', 'hosts'):
            candidate_path = os.path.join(path, 'inventory', candidate)
            if os.path.isfile(candidate_path):
                inventory_file = candidate_path
                break
        if not inventory_file:
            warnings.append('inventory/ exists but inventory.ini or hosts was not found')
        if not os.access(path, os.R_OK | os.X_OK):
            warnings.append('The web service cannot read/traverse this directory; adjust group ACLs manually')
        else:
            warnings.extend(text[0].upper() + text[1:] for text in closed_project(path))
        if editor_raw not in (raw, '', 'NoNe'):
            warnings.append('EDITOR_ROOT differs from ANSIBLE_DIR; save this step to synchronize them')
        if not os.path.isdir(os.path.join(path, 'playbooks')):
            warnings.append('playbooks/ was not found; editor browsing may work but playbook actions will not')
    # Listed by its owner: the web service may enter that home, not read it
    candidates = sorted(as_nfa_user(
        'for d in "$HOME"/*; do [[ ! -d $d/inventory || ! -d $d/playbooks ]] || printf "%s\\n" "$d"; done').splitlines())
    ready = disabled or (exists and bool(inventory_file) and not any(' cannot ' in w for w in warnings))
    print(json.dumps({'success': True, 'disabled': disabled, 'path': path,
                      'editor_root': '' if editor_raw == 'NoNe' else editor_raw,
                      'exists': exists, 'ready': ready, 'warnings': warnings,
                      'inventory_file': inventory_file, 'candidates': candidates}))
    sys.exit(0)

# ─── Action: enable/point/disable Ansible integration (writes ANSIBLE_DIR, NoNe = off) ───
if action == 'set-ansible':
    disable = post_data.get('disable', False)
    if not isinstance(disable, bool):
        print(json.dumps({'success': False, 'error': 'disable must be true or false'}))
        sys.exit(0)
    raw_val = post_data.get('ansible_dir', '')
    if not isinstance(raw_val, str):
        print(json.dumps({'success': False, 'error': 'ansible_dir must be a string'}))
        sys.exit(0)
    val = raw_val.strip()
    if disable or not val:
        new_val = 'NoNe'
    else:
        if (len(val) > 4096 or not os.path.isabs(val)
                or any(char in val for char in ('\x00', '\r', '\n'))):
            print(json.dumps({'success': False, 'error': 'Ansible directory must be a safe absolute path'}))
            sys.exit(0)
        val = os.path.realpath(val)
        if os.path.isdir(val) and not can_write_project(val):  # as the installer does
            as_nfa_user('[[ -d $2/inventory ]] && exec "$1" "$2" "$3"', os.path.join(nfa_dir, 'open-project.sh'),
                        val, pwd.getpwuid(os.getuid()).pw_name)
        if not (os.path.isdir(val) and os.path.isdir(os.path.join(val, 'inventory'))):
            closed = as_nfa_user('[[ -d $1/inventory ]] && echo yes', val)
            print(json.dumps({'success': False, 'error': (
                'The web service cannot enter this directory or a folder above it: ' if closed else
                'Directory not found or missing an inventory/ folder: ') + val}))
            sys.exit(0)
        new_val = val
    conf_status = write_conf({'ANSIBLE_DIR': new_val, 'EDITOR_ROOT': new_val})
    if conf_status:
        warnings = []
        ready = True
        if new_val != 'NoNe':
            inv = os.path.join(new_val, 'inventory')
            if not any(os.path.isfile(os.path.join(inv, name)) for name in ('inventory.ini', 'hosts')):
                warnings.append('Saved, but inventory/inventory.ini or inventory/hosts is missing')
                ready = False
            if not os.access(new_val, os.R_OK | os.X_OK):
                warnings.append('Saved, but the web service cannot read/traverse this directory; grant an appropriate group ACL')
                ready = False
            else:
                closed = closed_project(new_val)
                warnings.extend('Saved, but ' + text for text in closed)
                ready = ready and not closed
            if not os.path.isdir(os.path.join(new_val, 'playbooks')):
                warnings.append('playbooks/ is missing; playbook actions will remain unavailable')
        print(json.dumps({'success': True, 'disabled': new_val == 'NoNe',
                          'path': '' if new_val == 'NoNe' else new_val,
                          'editor_root': '' if new_val == 'NoNe' else new_val,
                          'ready': ready, 'warnings': warnings}))
    elif conf_status is None:
        print(json.dumps({'success': False, 'error': WRITE_CONF_DIVERGED_ERROR}))
    else:
        print(json.dumps({'success': False, 'error': 'Failed to write config'}))
    sys.exit(0)

# ─── Action: read dashboard instance name ───
if action == 'get-hostname':
    value = read_conf().get('NFA_HOSTNAME', 'nfa').strip()
    if not NFA_HOSTNAME_RE.fullmatch(value):
        value = 'nfa'
    print(json.dumps({'success': True, 'hostname': value}))
    sys.exit(0)

# ─── Action: set dashboard instance name ───
if action == 'set-hostname':
    value = post_data.get('hostname')
    if not isinstance(value, str):
        print(json.dumps({'success': False, 'error': 'Hostname must be a string'}))
        sys.exit(0)
    value = value.strip()
    if not NFA_HOSTNAME_RE.fullmatch(value):
        print(json.dumps({
            'success': False,
            'error': 'Use 1-64 letters, numbers, dots, underscores or hyphens',
        }))
        sys.exit(0)
    conf_status = write_conf({'NFA_HOSTNAME': value})
    if conf_status:
        print(json.dumps({'success': True, 'hostname': value}))
    elif conf_status is None:
        print(json.dumps({'success': False, 'error': WRITE_CONF_DIVERGED_ERROR}))
    else:
        print(json.dumps({'success': False, 'error': 'Failed to write config'}))
    sys.exit(0)

# ─── Actions: Cable Check and the exports (Run step) ───
# The login page's entry without a password: the LLDP, Link Flap, BER and
# Hardware views for cabling work. And the exports, the LLDP results and the
# topology files without a session. Each is on unless the configuration switches
# it off; html/auth-guard.sh and html/auth-api.sh read the keys the same way.
CABLE_CHECK_OFF_VALUES = ('false', '0', 'no', 'n', 'off')

def says_on(value):
    # "false # ticket 4711" and "false;" as well: what does not say on is off
    return re.split(r'\s#', value)[0].strip(' \t"\'').casefold() in ('', 'true', '1', 'yes', 'y', 'on')

def switched_on(key):
    return says_on(read_conf().get(key, 'true'))

def answer_switch(key):
    print(json.dumps({'success': True, 'enabled': switched_on(key)}))
    sys.exit(0)

def set_switch(key):
    value = post_data.get('enabled')
    if not isinstance(value, bool):
        print(json.dumps({'success': False, 'error': 'Invalid value for enabled'}))
        sys.exit(0)
    conf_status = write_conf({key: 'true' if value else 'false'})
    if conf_status:
        # The session of Cable Check opens some of the exports, whatever its box on the page says
        print(json.dumps({'success': True, 'enabled': value,
                          **({'cable_check': switched_on('CABLE_CHECK')} if key == 'PUBLIC_EXPORTS' else {})}))
    elif conf_status is None:
        print(json.dumps({'success': False, 'error': WRITE_CONF_DIVERGED_ERROR}))
    else:
        print(json.dumps({'success': False, 'error': 'Failed to write config'}))
    sys.exit(0)

if action == 'get-cable-check':
    answer_switch('CABLE_CHECK')

if action == 'set-cable-check':
    set_switch('CABLE_CHECK')

if action == 'get-public-exports':
    answer_switch('PUBLIC_EXPORTS')

if action == 'set-public-exports':
    set_switch('PUBLIC_EXPORTS')

# The cards of the Run step send only what was changed on the page. A save answers
# with all values of its card as they are now, as the get action does: somebody else
# may have changed the others.

# ─── Action: read collection parallelism ───
def parallel_answer():
    conf = read_conf()
    def _pint(key, default):
        try:
            return int(conf.get(key, default))
        except Exception:
            return default
    return {'success': True,
            'monitor': _pint('MONITOR_MAX_PARALLEL', 100),
            'lldp': _pint('LLDP_MAX_PARALLEL', 100),
            'assets': _pint('ASSETS_MAX_PARALLEL', 100),
            'getconfigs': _pint('GET_CONFIGS_MAX_PARALLEL', 100)}

if action == 'get-parallel':
    print(json.dumps(parallel_answer()))
    sys.exit(0)

# ─── Action: set collection parallelism ───
if action == 'set-parallel':
    # Accept any integer in the same 1-2000 range the backup importer allows
    # (nfa/backup_import.py _PORTABLE_INTEGER_RANGES) so a persisted custom
    # value the UI shows as the current option can always be saved back.
    keymap = {'monitor': 'MONITOR_MAX_PARALLEL', 'lldp': 'LLDP_MAX_PARALLEL',
              'assets': 'ASSETS_MAX_PARALLEL', 'getconfigs': 'GET_CONFIGS_MAX_PARALLEL'}
    pairs = {}
    for fk, ck in keymap.items():
        # The page sends what was changed on it. Keep the stored value of the others.
        if fk not in post_data:
            continue
        try:
            v = int(post_data.get(fk))
        except Exception:
            print(json.dumps({'success': False, 'error': 'Invalid value for ' + fk}))
            sys.exit(0)
        if not 1 <= v <= 2000:
            print(json.dumps({'success': False, 'error': 'Value for ' + fk + ' must be between 1 and 2000'}))
            sys.exit(0)
        pairs[ck] = v
    conf_status = write_conf(pairs)
    if conf_status:
        print(json.dumps(parallel_answer()))
    elif conf_status is None:
        print(json.dumps({'success': False, 'error': WRITE_CONF_DIVERGED_ERROR}))
    else:
        print(json.dumps({'success': False, 'error': 'Failed to write config'}))
    sys.exit(0)

# ─── Actions: collection skip toggles (Run step) ───
# field name -> conf key; every toggle defaults to false (collection on).
COLLECTION_SKIP_KEYS = {
    'skip_optical': 'SKIP_OPTICAL',
    'skip_l1': 'SKIP_L1',
    'skip_duplicate': 'SKIP_DUPLICATE',
    'skip_evpn_mh': 'SKIP_EVPN_MH',
    'skip_pfc_ecn': 'SKIP_PFC_ECN',
    'skip_config_drift': 'SKIP_CONFIG_DRIFT',
    'skip_routes': 'SKIP_ROUTES',
    'skip_fabric_check': 'SKIP_FABRIC_CHECK',
    'skip_predictive': 'SKIP_PREDICTIVE',
    'skip_assets': 'SKIP_ASSETS',
    'skip_lldp': 'SKIP_LLDP',
    'skip_monitor': 'SKIP_MONITOR',
    'skip_fabric_scan': 'SKIP_FABRIC_SCAN',
    'skip_alerts': 'SKIP_ALERTS',
    'read_optics_on_5_11': 'READ_OPTICS_ON_5_11',
}

def collection_answer():
    conf = read_conf()
    out = {
        fk: conf.get(ck, 'false').strip().casefold() in ('true', '1', 'yes', 'y', 'on')
        for fk, ck in COLLECTION_SKIP_KEYS.items()
    }
    return {'success': True, **out}

if action == 'get-collection-options':
    print(json.dumps(collection_answer()))
    sys.exit(0)

if action == 'set-collection-options':
    pairs = {}
    for fk, ck in COLLECTION_SKIP_KEYS.items():
        # The page sends what was changed on it. Keep the stored setting of the others.
        if fk not in post_data:
            continue
        v = post_data.get(fk)
        if not isinstance(v, bool):
            print(json.dumps({'success': False, 'error': 'Invalid value for ' + fk}))
            sys.exit(0)
        pairs[ck] = 'true' if v else 'false'
    conf_status = write_conf(pairs)
    if conf_status:
        print(json.dumps(collection_answer()))
    elif conf_status is None:
        print(json.dumps({'success': False, 'error': WRITE_CONF_DIVERGED_ERROR}))
    else:
        print(json.dumps({'success': False, 'error': 'Failed to write config'}))
    sys.exit(0)

# ─── Actions: transceiver firmware collection settings (Run step) ───
def transceiver_fw_answer():
    conf = read_conf()

    def _tfw_int(key, fallback):
        try:
            return int(str(conf.get(key, fallback)).strip())
        except (TypeError, ValueError):
            return fallback

    policy = str(conf.get('TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY', 'skip')).strip().casefold()
    if policy not in ('skip', 'run'):
        policy = 'skip'
    return {
        'success': True,
        'skip_models': str(conf.get('TRANSCEIVER_FW_SKIP_MODELS', '')),
        'unknown_model_policy': policy,
        'max_parallel': _tfw_int('TRANSCEIVER_FW_MAX_PARALLEL', 10),
        'min_interval': _tfw_int('TRANSCEIVER_FW_MIN_INTERVAL', 1800),
        'ssh_timeout': _tfw_int('TRANSCEIVER_FW_SSH_TIMEOUT', 300),
    }

if action == 'get-transceiver-fw':
    print(json.dumps(transceiver_fw_answer()))
    sys.exit(0)

if action == 'set-transceiver-fw':
    # Ranges mirror nfa/backup_import.py _PORTABLE_INTEGER_RANGES so a saved
    # value always round-trips through backup export/import unchanged.
    # The page sends what was changed on it. Keep the stored value of the others.
    skip_models = post_data.get('skip_models', '')
    if not isinstance(skip_models, str) or len(skip_models) > 512:
        print(json.dumps({'success': False, 'error': 'Invalid value for skip_models'}))
        sys.exit(0)
    skip_models = skip_models.strip()
    if skip_models and not re.fullmatch(
            r'[A-Za-z0-9_.\-]+(?:[\s,]+[A-Za-z0-9_.\-]+)*', skip_models):
        print(json.dumps({'success': False,
                          'error': 'Skip models must be model IDs separated by spaces or commas'}))
        sys.exit(0)
    # The collector splits the list on whitespace only; normalize commas away.
    skip_models = ' '.join(re.split(r'[\s,]+', skip_models)) if skip_models else ''
    policy = str(post_data.get('unknown_model_policy', 'skip')).strip().casefold()
    if policy not in ('skip', 'run'):
        print(json.dumps({'success': False,
                          'error': 'Unknown model policy must be "skip" or "run"'}))
        sys.exit(0)
    tfw_ranges = {
        'max_parallel': ('TRANSCEIVER_FW_MAX_PARALLEL', 1, 1000),
        'min_interval': ('TRANSCEIVER_FW_MIN_INTERVAL', 0, 604800),
        'ssh_timeout': ('TRANSCEIVER_FW_SSH_TIMEOUT', 1, 86400),
    }
    pairs = {}
    if 'skip_models' in post_data:
        pairs['TRANSCEIVER_FW_SKIP_MODELS'] = skip_models
    if 'unknown_model_policy' in post_data:
        pairs['TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY'] = policy
    for fk, (ck, low, high) in tfw_ranges.items():
        if fk not in post_data:
            continue
        try:
            v = int(post_data.get(fk))
        except Exception:
            print(json.dumps({'success': False, 'error': 'Invalid value for ' + fk}))
            sys.exit(0)
        if not low <= v <= high:
            print(json.dumps({'success': False,
                              'error': f'Value for {fk} must be between {low} and {high}'}))
            sys.exit(0)
        pairs[ck] = v
    conf_status = write_conf(pairs)
    if conf_status:
        print(json.dumps(transceiver_fw_answer()))
    elif conf_status is None:
        print(json.dumps({'success': False, 'error': WRITE_CONF_DIVERGED_ERROR}))
    else:
        print(json.dumps({'success': False, 'error': 'Failed to write config'}))
    sys.exit(0)

# ─── Update from inside a container ───
# A container cannot replace its image, but the files of NFA in it can be
# replaced: docker/inplace-update.py lays a release out beside the running NFA
# and puts it in place when the container starts again. The online update
# fetches the source archive every image build publishes.
INPLACE_TOOL = '/usr/local/libexec/nfa-inplace-update.py'
INPLACE_STATUS = '/var/lib/nfa-inplace/status.json'
INPLACE_SOURCE_URL = 'https://aliaydemir.com/nfa-src.tar.gz'
INPLACE_MOUNTINFO = '/proc/self/mountinfo'
INPLACE_ROOT = '/'
INPLACE_HOST_UPDATE = ('Update on the host that runs the container, with the steps under '
                       'Updating in DOCKER.md.')
INPLACE_OLD_IMAGE = 'The image of this container is from before updates from inside it. ' + INPLACE_HOST_UPDATE

def inplace_update_is_mounted(path):
    """Mounted, by the device or by the mount table, which the update program reads:
    a volume on the file system of the container's own root has the same device."""
    if os.path.ismount(path):
        return True
    try:
        with open(INPLACE_MOUNTINFO, encoding='utf-8', errors='replace') as handle:
            for line in handle:
                fields = line.split(' ')
                if len(fields) > 4 and re.sub(
                        r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), fields[4]) == path:
                    return True
    except OSError:
        pass
    return False

def inplace_update_blocked():
    """Why a release cannot be put into this container, or '' when it can."""
    if not os.path.isfile(INPLACE_TOOL):
        return INPLACE_OLD_IMAGE
    # A tree that is a volume as a whole is the volume's, not the image's; the
    # update program refuses it for the same reason (volume_under there).
    for tree in (web_root, nfa_dir, '/usr/local/bin', '/usr/local/libexec',
                 '/etc/nginx/sites-available'):
        path = tree
        while path != INPLACE_ROOT and path != os.path.dirname(path):
            if inplace_update_is_mounted(path):
                return (tree + ' of this container is on a volume of its own (mounted on ' + path
                        + '). A release put in from inside would replace what that volume holds. '
                        + INPLACE_HOST_UPDATE)
            path = os.path.dirname(path)
    if not inplace_update_is_mounted(os.path.join(nfa_dir, 'config')):
        return ('This container keeps its settings inside itself: nothing is mounted on '
                + os.path.join(nfa_dir, 'config') + '. Putting a release in would set them back '
                'to those of the image. Use the steps for a container without volumes under '
                'Updating in DOCKER.md, which carry the settings over.')
    return ''

def inplace_update_info():
    """What the Update step shows in a container; never more than the summary."""
    info = {'blocked': inplace_update_blocked(), 'source': INPLACE_SOURCE_URL}
    if info['blocked'] == INPLACE_OLD_IMAGE:
        info['host_update_required'] = True
    try:
        with open(INPLACE_STATUS, encoding='utf-8') as handle:
            status = json.load(handle)
    except (OSError, ValueError):
        status = {}
    if isinstance(status, dict) and status:
        for key in ('image_version', 'version', 'data_version'):
            if isinstance(status.get(key), str):
                info[key] = status[key][:32]
        info['behind_data'] = status.get('behind_data') is True
        last = status.get('last')
        if isinstance(last, dict):
            info['last'] = {key: str(last[key])[:400] for key in ('state', 'from', 'to', 'reason')
                            if key in last}
    return info

def inplace_update_requires_host(display, exit_code):
    """Only a Docker image refusal from check_release warrants the host commands."""
    if exit_code != 3 or not os.path.exists('/.dockerenv'):
        return False
    # Other refusals (including mounted trees) share exit 3 and the guide link.
    # Inspect the final stage error only, never text from earlier in the log.
    tail = display.rsplit('\n', 2)
    if len(tail) < 2 or tail[-1] != '--- preparation finished (exit 3) ---':
        return False
    error = tail[-2]
    if not error.endswith(INPLACE_HOST_UPDATE):
        return False
    if not (error.startswith('ERROR: The image of this container does not say what it holds,')
            or re.match(r'^ERROR: NFA [0-9.]+ (?:needs a newer image than |begins its start differently from )', error)):
        return False
    # A persistent .nfa-state can outlive the image that refused this release.
    match = re.search(r'--- preparing NFA ([0-9]+(?:\.[0-9]+){1,3}) for this container ---$', tail[0])
    if not match:
        return True
    try:
        with open(os.path.join(web_root, 'VERSION'), encoding='utf-8') as handle:
            running = handle.read(64).strip()
        if re.fullmatch(r'[0-9]+(?:\.[0-9]+){1,3}', running):
            return tuple(map(int, running.split('.'))) < tuple(map(int, match[1].split('.')))
    except (OSError, ValueError):
        pass
    return True

# ─── Action: environment info (is this running inside Docker?) ───
if action == 'env':
    docker = os.path.exists('/.dockerenv')
    # What a container holds without a volume is gone when it is created
    # again by hand. Name what has no mount of its own.
    volatile = []
    if docker:
        home = os.path.expanduser('~' + nfa_user)
        # The guide's way with files of the host mounts these alone
        single = {'system settings': ['/etc/nfa.conf'],
                  'SSH keys': [os.path.join(home, '.ssh', name) for name in ('id_ed25519', 'id_rsa')]}
        for label, path in (('settings', os.path.join(nfa_dir, 'config')),
                            ('system settings', os.path.join(nfa_dir, 'system-config')),
                            ('SSH keys', os.path.join(home, '.ssh')),
                            ('results', os.path.join(nfa_dir, 'monitor-results'))):
            if not any(map(inplace_update_is_mounted, [path, *single.get(label, ())])):
                volatile.append(label)
    answer = {'success': True, 'docker': docker, 'volatile': volatile}
    if docker:
        answer['inplace'] = inplace_update_info()
    print(json.dumps(answer))
    sys.exit(0)

# ─── Action: Update NFA (git pull + ./install.sh -y [--backup]) into a tailable log ───
# In a container the online update downloads the published source archive and
# goes the way of the offline one from there.
inplace_download = ''
if action == 'update' and os.path.exists('/.dockerenv'):
    inplace_download = INPLACE_SOURCE_URL
    action = 'update-offline'

if action == 'update':
    backup = post_data.get('backup', False)
    if not isinstance(backup, bool):
        print(json.dumps({'success': False, 'error': 'backup must be true or false'}))
        sys.exit(0)
    url = 'https://github.com/aliaydemir/nfa-src.git'
    # Stage the runner + log in ~/.nfa-state, NOT inside nfa_dir: install.sh wipes/
    # replaces the nfa dir during an update (that's why it preserves data), which would
    # delete the log mid-run. A dedicated hidden dir in HOME survives the install and keeps
    # the home directory tidy.
    home_dir = os.path.expanduser('~' + nfa_user)
    state_dir = os.path.join(home_dir, '.nfa-state')
    try:
        prepared = subprocess.run(
            ['sudo', '-u', nfa_user, 'mkdir', '-p', state_dir],
            capture_output=True, text=True, timeout=10,
        )
        if prepared.returncode != 0:
            raise RuntimeError('Could not prepare the update state directory')
    except Exception as exc:
        print(json.dumps({'success': False, 'error': str(exc)[:200]}))
        sys.exit(0)
    script_path = os.path.join(state_dir, 'update-run.sh')
    log_path = os.path.join(state_dir, 'update.log')
    try:
        with setup_job_start_guard():
            job_id, job_error = reserve_background_job(state_dir, 'update', log_path)
    except Exception as exc:
        print(json.dumps({'success': False, 'error': 'Could not reserve the update: ' + str(exc)[:160]}))
        sys.exit(0)
    if job_error:
        print(json.dumps({'success': False, 'conflict': True, 'error': job_error}))
        sys.exit(0)
    pid_path = os.path.join(state_dir, 'update.pid')
    active_path = os.path.join(state_dir, 'update.active')
    SCRIPT = '''#!/usr/bin/env bash
ACTIVE="__ACTIVE__"
PIDFILE="__PID__"
JOB_ID="__JOB__"
START_TIME=$(awk '{print $22}' "/proc/$$/stat" 2>/dev/null || true)
if [[ "$START_TIME" =~ ^[1-9][0-9]*$ ]]; then
    printf '%s %s %s\\n' "$JOB_ID" "$$" "$START_TIME" > "$PIDFILE"
else
    printf '%s %s\\n' "$JOB_ID" "$$" > "$PIDFILE"
fi
cleanup_update_job() { rc=$?; exec 8>"${ACTIVE%.active}.start.lock"; if flock -x 8; then current=$(cat "$ACTIVE/job_id" 2>/dev/null || true); if [ "$current" = "$JOB_ID" ]; then rm -f "$PIDFILE" "$ACTIVE/job_id" "$ACTIVE/created"; rmdir "$ACTIVE" 2>/dev/null || true; fi; fi; trap - EXIT; exit "$rc"; }
trap cleanup_update_job EXIT
if [[ -x /usr/local/bin/nfa-config ]]; then
    eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
fi
SRC="${NFA_SRC:-}"
HOMESRC="$HOME/nfa-src"
URL="__URL__"
LOG="__LOG__"
: # log already initialized with the job marker by the reservation transaction
(
  echo "=== NFA Update $(date) ==="
  if [ -n "$SRC" ] && [ -e "$SRC/.git" ]; then
    cd "$SRC" || { echo "ERROR: cannot enter source repo: $SRC"; exit 10; }
  elif [ -e "$HOMESRC/.git" ]; then
    cd "$HOMESRC" || { echo "ERROR: cannot enter source repo: $HOMESRC"; exit 10; }
  else
    fresh_clone=""
    if [ -e "$HOMESRC" ] || [ -L "$HOMESRC" ]; then
      fresh_clone=$(mktemp -d "$HOME/nfa-online-src.XXXXXXXX") || exit 11
      HOMESRC="$fresh_clone"
    fi
    echo "Source repo not found (NFA_SRC=$SRC); cloning $URL -> $HOMESRC"
    if ! GIT_TERMINAL_PROMPT=0 git clone "$URL" "$HOMESRC"; then
      [ -z "$fresh_clone" ] || rm -rf -- "$fresh_clone"
      echo "ERROR: git clone failed"; exit 11
    fi
    cd "$HOMESRC" || { echo "ERROR: cannot enter cloned source repo"; exit 10; }
  fi
  echo "--- git pull (in $(pwd)) ---"
  GIT_TERMINAL_PROMPT=0 timeout 120 git pull 2>&1
  git_rc=$?
  if [ "$git_rc" -ne 0 ]; then
    echo "ERROR: git pull failed (exit $git_rc); update stopped before install"
    exit "$git_rc"
  fi
  echo "--- ./install.sh -y __BACKUP__ ---"
  ./install.sh -y __BACKUP__ 2>&1
  install_rc=$?
  echo "--- install finished (exit $install_rc) ---"
  exit "$install_rc"
) >> "$LOG" 2>&1
rc=$?
printf '__NFA_DONE__:%s\\n' "$rc" >> "$LOG"
exit "$rc"
'''
    script = (SCRIPT.replace('__URL__', url)
              .replace('__BACKUP__', '--backup' if backup else '')
              .replace('__LOG__', log_path)
              .replace('__ACTIVE__', active_path)
              .replace('__PID__', pid_path)
              .replace('__JOB__', job_id))
    try:
        w = subprocess.run(['sudo', '-u', nfa_user, 'tee', script_path],
                           input=script, capture_output=True, text=True, timeout=10)
        if w.returncode != 0:
            release_background_job(state_dir, 'update', job_id)
            print(json.dumps({'success': False, 'error': 'Could not stage update script'}))
            sys.exit(0)
        # Run the update in its OWN systemd transient unit (separate cgroup). install.sh
        # restarts fcgiwrap, and systemd kills the fcgiwrap.service cgroup on restart — a
        # plain nohup/setsid child stays in that cgroup (setsid changes the session, not the
        # cgroup) and gets killed mid-update. A transient unit is cgroup-independent and
        # survives. Fall back to nohup/setsid if systemd-run is unavailable.
        launch = ('if sudo systemd-run --no-block --collect '
                  '--uid=' + shlex.quote(nfa_user) + ' '
                  '--setenv=HOME=' + shlex.quote(home_dir) + ' '
                  '/bin/bash ' + shlex.quote(script_path) + ' 2>/dev/null; then :; '
                  'else nohup setsid /bin/bash ' + shlex.quote(script_path) + ' >/dev/null 2>&1 & fi')
        launcher = subprocess.Popen(['sudo', '-u', nfa_user, 'bash', '-c', launch],
                                    start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            launcher_rc = launcher.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            launcher_rc = None
        if launcher_rc not in (None, 0):
            release_background_job(state_dir, 'update', job_id)
            print(json.dumps({'success': False, 'error': 'Detached update launch failed immediately'}))
            sys.exit(0)
        print(json.dumps({'success': True, 'message': 'Update started', 'job_id': job_id}))
    except Exception as e:
        release_background_job(state_dir, 'update', job_id)
        print(json.dumps({'success': False, 'error': str(e)}))
    sys.exit(0)

# ─── Action: Offline Update (apply a source tarball already on the host; no network/GitHub) ───
if action == 'update-offline':
    raw_tarball = post_data.get('path') or '/tmp/nfa-src.tar.gz'
    if not isinstance(raw_tarball, str):
        print(json.dumps({'success': False, 'error': 'Offline update path must be a string'}))
        sys.exit(0)
    tarball = raw_tarball.strip()
    if inplace_download:
        # Fetched by the runner, into the state directory of the service user.
        tarball = os.path.join(os.path.expanduser('~' + nfa_user), '.nfa-state', 'update-download.tar.gz')
    # Docker: the release is put into this container; what stands in its way
    # is said before anything is started.
    if os.path.exists('/.dockerenv'):
        blocked = inplace_update_blocked()
        if blocked:
            cleanup_uploaded_tarball(tarball)
            print(json.dumps({'success': False, 'docker': True, 'error': blocked,
                              'host_update_required': blocked == INPLACE_OLD_IMAGE}))
            sys.exit(0)
    backup = post_data.get('backup', False)
    if not isinstance(backup, bool):
        cleanup_uploaded_tarball(tarball)
        print(json.dumps({'success': False, 'error': 'backup must be true or false'}))
        sys.exit(0)
    # Strict path: absolute, no traversal, no shell metacharacters (it is substituted into the
    # runner script below, so this also prevents shell injection).
    if not re.match(r'^/[A-Za-z0-9._/-]+$', tarball) or '..' in tarball:
        cleanup_uploaded_tarball(tarball)
        print(json.dumps({'success': False, 'error': 'Enter a simple absolute path like /tmp/nfa-src.tar.gz (letters, digits, . _ - / only).'}))
        sys.exit(0)
    home_dir = os.path.expanduser('~' + nfa_user)
    state_dir = os.path.join(home_dir, '.nfa-state')
    try:
        prepared = subprocess.run(
            ['sudo', '-u', nfa_user, 'mkdir', '-p', state_dir],
            capture_output=True, text=True, timeout=10,
        )
        if prepared.returncode != 0:
            raise RuntimeError('Could not prepare the offline update state directory')
    except Exception as exc:
        cleanup_uploaded_tarball(tarball)
        print(json.dumps({'success': False, 'error': str(exc)[:200]}))
        sys.exit(0)
    script_path = os.path.join(state_dir, 'update-run.sh')
    log_path = os.path.join(state_dir, 'update.log')
    try:
        with setup_job_start_guard():
            job_id, job_error = reserve_background_job(state_dir, 'update', log_path)
    except Exception as exc:
        cleanup_uploaded_tarball(tarball)
        print(json.dumps({'success': False, 'error': 'Could not reserve the offline update: ' + str(exc)[:160]}))
        sys.exit(0)
    if job_error:
        cleanup_uploaded_tarball(tarball)
        print(json.dumps({'success': False, 'conflict': True, 'error': job_error}))
        sys.exit(0)
    pid_path = os.path.join(state_dir, 'update.pid')
    active_path = os.path.join(state_dir, 'update.active')
    # Same log + systemd-run isolation as action=update, so the existing update-log polling
    # and the UI live view work unchanged. The only difference is the source: extract a local
    # tarball instead of git pull/clone, then run install.sh -y (update mode = offline-safe:
    # it skips apt/pip/Monaco which only run on a fresh install).
    SCRIPT = '''#!/usr/bin/env bash
ACTIVE="__ACTIVE__"
PIDFILE="__PID__"
JOB_ID="__JOB__"
START_TIME=$(awk '{print $22}' "/proc/$$/stat" 2>/dev/null || true)
if [[ "$START_TIME" =~ ^[1-9][0-9]*$ ]]; then
    printf '%s %s %s\\n' "$JOB_ID" "$$" "$START_TIME" > "$PIDFILE"
else
    printf '%s %s\\n' "$JOB_ID" "$$" > "$PIDFILE"
fi
cleanup_update_job() { rc=$?; case "${TARBALL:-}" in /tmp/nfa-upload-src.*.tar.gz|"$HOME"/.nfa-state/update-download.tar.gz) rm -f -- "$TARBALL" "$TARBALL.sha256";; esac; exec 8>"${ACTIVE%.active}.start.lock"; if flock -x 8; then current=$(cat "$ACTIVE/job_id" 2>/dev/null || true); if [ "$current" = "$JOB_ID" ]; then rm -f "$PIDFILE" "$ACTIVE/job_id" "$ACTIVE/created"; rmdir "$ACTIVE" 2>/dev/null || true; fi; fi; trap - EXIT; exit "$rc"; }
trap cleanup_update_job EXIT
TARBALL="__TARBALL__"
DOWNLOAD="__DOWNLOAD__"
CONTAINER="__CONTAINER__"
INPLACE_TOOL="__INPLACE_TOOL__"
FABRIC_LOCK="__FABRIC_LOCK__"
LOG="__LOG__"
: # log already initialized with the job marker by the reservation transaction
(
  TMP=""
  trap '[ -z "$TMP" ] || rm -rf "$TMP"' EXIT
  if [ -n "$DOWNLOAD" ]; then
    echo "=== NFA Update $(date) ==="
    echo "--- downloading $DOWNLOAD ---"
    rm -f -- "$TARBALL" "$TARBALL.sha256"
    if ! curl -fsSL --proto '=https' --proto-redir '=https' --max-time 900 --max-filesize 1073741824 -o "$TARBALL" "$DOWNLOAD"; then
      echo "ERROR: the download failed. Where this container does not reach the site, download the archive on another machine and upload it under Offline update."
      exit 1
    fi
    # The site may publish a checksum beside the archive; it says that the
    # download is complete, not who built it.
    if curl -fsSL --proto '=https' --proto-redir '=https' --max-time 60 --max-filesize 4096 -o "$TARBALL.sha256" "$DOWNLOAD.sha256" 2>/dev/null; then
      expected=$(awk 'NR==1 {print $1}' "$TARBALL.sha256")
      # A site that answers a page for a file it does not have publishes none.
      if [[ "$expected" =~ ^[0-9A-Fa-f]{64}$ ]]; then
        actual=$(sha256sum "$TARBALL" | awk '{print $1}')
        if [ "${expected,,}" != "$actual" ]; then
          echo "ERROR: the archive does not match the SHA-256 published beside it; nothing was changed."
          exit 1
        fi
        echo "--- SHA-256 matches the one published beside the archive ---"
      fi
    fi
  else
    echo "=== NFA Offline Update $(date) ==="
  fi
  echo "--- tarball: $TARBALL ---"
  if [ ! -f "$TARBALL" ]; then echo "ERROR: tarball not found (or not readable by $(whoami)): $TARBALL"; exit 1; fi
  TMP="$(mktemp -d "$HOME/.nfa-offline-src.XXXXXXXX")" || exit 12
  echo "--- validating and extracting safely ---"
  if ! python3 - "$TARBALL" "$TMP" <<'PYSAFE'
import os
import pathlib
import shutil
import sys
import tarfile

archive_path, destination = sys.argv[1:]
max_members = 100000
max_member_bytes = 256 * 1024 * 1024
max_total_bytes = 1024 * 1024 * 1024
seen = set()

def safe_parts(name):
    if not isinstance(name, str) or not name or "\\\\" in name or "\\x00" in name:
        raise ValueError("archive contains an unsafe member name")
    path = pathlib.PurePosixPath(name)
    parts = tuple(part for part in path.parts if part not in ("", "."))
    if path.is_absolute() or ".." in parts or not parts:
        raise ValueError("archive contains an unsafe member path: " + name[:160])
    if len(name) > 4096 or any(len(part.encode("utf-8")) > 255 for part in parts):
        raise ValueError("archive member path is too long")
    return parts

try:
    with tarfile.open(archive_path, mode="r:gz") as archive:
        members = archive.getmembers()
        if len(members) > max_members:
            raise ValueError("archive contains too many members")
        total = 0
        planned = []
        for member in members:
            if member.isdir() and member.name.rstrip("/") in ("", "."):
                continue
            parts = safe_parts(member.name)
            normalized = "/".join(parts)
            if normalized in seen:
                raise ValueError("archive contains duplicate member: " + normalized[:160])
            seen.add(normalized)
            if not (member.isdir() or member.isfile()):
                raise ValueError("archive links/devices are not allowed: " + normalized[:160])
            if member.size < 0 or member.size > max_member_bytes:
                raise ValueError("archive member is too large: " + normalized[:160])
            total += member.size
            if total > max_total_bytes:
                raise ValueError("expanded archive exceeds 1 GiB")
            planned.append((member, parts))

        root = os.path.realpath(destination)
        for member, parts in planned:
            target = os.path.join(root, *parts)
            parent = target if member.isdir() else os.path.dirname(target)
            os.makedirs(parent, mode=0o755, exist_ok=True)
            if os.path.commonpath((root, os.path.realpath(parent))) != root:
                raise ValueError("archive member escaped the extraction directory")
            if member.isdir():
                if not os.path.isdir(target):
                    raise ValueError("archive directory conflicts with a file")
                continue
            source = archive.extractfile(member)
            if source is None:
                raise ValueError("archive member could not be read")
            try:
                with open(target, "xb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                    output.flush()
                    os.fsync(output.fileno())
            finally:
                source.close()
            mode = member.mode & 0o777
            os.chmod(target, mode or 0o644)
except (OSError, tarfile.TarError, ValueError) as error:
    print("ERROR: safe archive extraction failed: " + str(error), file=sys.stderr)
    raise SystemExit(1)
PYSAFE
  then
    echo "ERROR: extract failed (invalid, unsafe, or over-sized .tar.gz)"
    exit 1
  fi
  # The download has been extracted. In a container this job is ended with
  # the container, before it could remove the file at its own end.
  [ -z "$DOWNLOAD" ] || rm -f -- "$TARBALL" "$TARBALL.sha256"
  INSTALLER="$(find "$TMP" -maxdepth 2 -name install.sh -type f 2>/dev/null | head -1)"
  if [ -z "$INSTALLER" ]; then echo "ERROR: install.sh not found inside the tarball"; exit 1; fi
  SRCDIR="$(dirname "$INSTALLER")"
  cd "$SRCDIR" || { echo "ERROR: cannot enter extracted source: $SRCDIR"; exit 12; }
  echo "--- source: $(pwd -P) ---"
  if [ -n "$CONTAINER" ]; then
    # A container: the release is laid out beside the running NFA. It is put
    # in place by the next start of the container (docker/inplace-update.py).
    echo "--- preparing NFA $(head -c 32 VERSION 2>/dev/null | head -1) for this container ---"
    sudo -n /usr/bin/python3 "$INPLACE_TOOL" stage --source "$(pwd -P)" --log "$LOG" --job "$JOB_ID" 2>&1
    stage_rc=$?
    echo "--- preparation finished (exit $stage_rc) ---"
    exit "$stage_rc"
  fi
  chmod +x ./install.sh 2>/dev/null
  echo "--- ./install.sh -y __BACKUP__ (offline) ---"
  NFA_OFFLINE_UPDATE=1 ./install.sh -y __BACKUP__ 2>&1
  install_rc=$?
  # Older release archives register the extracted source during installation.
  # Keep their checkout available to maintenance if it has become active.
  if grep -Fxq "NFA_SRC=$(pwd -P)" /etc/nfa.conf 2>/dev/null; then TMP=""; fi
  echo "--- install finished (exit $install_rc) ---"
  exit "$install_rc"
) >> "$LOG" 2>&1
rc=$?
if [ "$rc" -eq 0 ] && [ -n "$CONTAINER" ] && { exec 7<"$FABRIC_LOCK"; } 2>/dev/null; then
  # A deploy, diff, generate or device upgrade would end halfway with the
  # container. This job keeps the lock, so no other one starts before that.
  if ! flock -n 7; then
    echo "--- waiting for a running deploy, diff, generate or device upgrade to finish ---" >> "$LOG"
    if ! flock -w "${NFA_UPDATE_LOCK_TIMEOUT:-600}" 7; then
      echo "ERROR: it is still running, so the container was not started again. The release is prepared: restart the container on the host (docker restart) when the job has finished." >> "$LOG"
      rc=1
    fi
  fi
fi
if [ "$rc" -eq 0 ] && [ -n "$CONTAINER" ]; then
  # The start of the container that follows puts the release in place and
  # writes how that went, with the exit status, to this log. Nothing more is
  # written here unless the container does not go down.
  {
    echo "--- starting the container again to put the release in place ---"
    echo "    It comes back by a restart policy of unless-stopped (as in the guide) or always."
    echo "    With on-failure or without a policy it stays down: start it on the host with docker start."
  } >> "$LOG"
  sleep "${NFA_INPLACE_RESTART_PAUSE:-4}"
  sudo -n /usr/bin/python3 "$INPLACE_TOOL" restart >> "$LOG" 2>&1
  sleep "${NFA_INPLACE_RESTART_WAIT:-120}"
  echo "ERROR: the container did not go down. Start it again on the host (docker restart): the release is put in place when it starts." >> "$LOG"
  rc=1
fi
printf '__NFA_DONE__:%s\\n' "$rc" >> "$LOG"
exit "$rc"
'''
    script = (SCRIPT.replace('__TARBALL__', tarball)
              .replace('__DOWNLOAD__', inplace_download)
              .replace('__CONTAINER__', 'yes' if os.path.exists('/.dockerenv') else '')
              .replace('__INPLACE_TOOL__', INPLACE_TOOL)
              .replace('__FABRIC_LOCK__', os.path.join(web_root, '.locks', 'fabric-api.lock'))
              .replace('__BACKUP__', '--backup' if backup else '')
              .replace('__LOG__', log_path)
              .replace('__ACTIVE__', active_path)
              .replace('__PID__', pid_path)
              .replace('__JOB__', job_id))
    try:
        w = subprocess.run(['sudo', '-u', nfa_user, 'tee', script_path],
                           input=script, capture_output=True, text=True, timeout=10)
        if w.returncode != 0:
            release_background_job(state_dir, 'update', job_id)
            cleanup_uploaded_tarball(tarball)
            print(json.dumps({'success': False, 'error': 'Could not stage update script'}))
            sys.exit(0)
        launch = ('if sudo systemd-run --no-block --collect '
                  '--uid=' + shlex.quote(nfa_user) + ' '
                  '--setenv=HOME=' + shlex.quote(home_dir) + ' '
                  '/bin/bash ' + shlex.quote(script_path) + ' 2>/dev/null; then :; '
                  'else nohup setsid /bin/bash ' + shlex.quote(script_path) + ' >/dev/null 2>&1 & fi')
        launcher = subprocess.Popen(['sudo', '-u', nfa_user, 'bash', '-c', launch],
                                    start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            launcher_rc = launcher.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            launcher_rc = None
        if launcher_rc not in (None, 0):
            release_background_job(state_dir, 'update', job_id)
            cleanup_uploaded_tarball(tarball)
            print(json.dumps({'success': False, 'error': 'Detached offline update launch failed immediately'}))
            sys.exit(0)
        # The service-user runner cannot delete this www-data-owned tarball from
        # sticky /tmp; record it so update-log removes it once the update ends.
        record_pending_upload(tarball, 'update', job_id)
        print(json.dumps({'success': True, 'job_id': job_id,
                          'message': 'Update started' if inplace_download else 'Offline update started'}))
    except Exception as e:
        release_background_job(state_dir, 'update', job_id)
        cleanup_uploaded_tarball(tarball)
        print(json.dumps({'success': False, 'error': str(e)}))
    sys.exit(0)

# ─── Action: Tail the update log started by action=update ───
if action == 'update-log':
    state_dir = os.path.join(os.path.expanduser('~' + nfa_user), '.nfa-state')
    log_path = os.path.join(state_dir, 'update.log')
    active_path = os.path.join(state_dir, 'update.active')
    pid_path = os.path.join(state_dir, 'update.pid')
    display, exit_code, ok, log_job_id, status = follow_job(
        state_dir, 'update', log_path)
    if status['done'] and not status['running']:
        # The service-user runner could not unlink a browser-uploaded tarball
        # (www-data-owned, sticky /tmp); reap it now that the update has ended.
        cleanup_pending_upload('update', log_job_id)
    print(json.dumps({'success': True, 'done': status['done'],
                      'ok': ok and status['done'],
                      'running': status['running'], 'job_id': status['job_id'],
                      'pid_recorded': status['pid_recorded'],
                      'stale_reservation': status['stale_reservation'],
                      'web_unhealthy': status['done'] and update_web_unhealthy(display, exit_code),
                      'host_update_required': status['done'] and inplace_update_requires_host(display, exit_code),
                      'exit_code': exit_code if status['done'] else None,
                      'log': display}))
    sys.exit(0)

# ─── NetAgent add-on ───
# NetAgent is another program with its own service and web UI (port 8787). It
# is installed from one archive, into ~/netagent of the NFA service user, by
# its own installer. NFA starts that job, shows its log and the state of the
# service; it does not ship NetAgent and does not run inside it.
NETAGENT_UNIT = '/etc/systemd/system/netagent.service'
# In a container no systemd runs NetAgent: the image's nfa-netagent-service
# does (docker/nfa-netagent-service). An image from before it cannot.
NETAGENT_SUPERVISOR = '/usr/local/libexec/nfa-netagent-service'
NETAGENT_SUPERVISOR_PID = '/run/nfa-netagent.pid'
NETAGENT_SERVICE_LOG = '/var/log/nfa/netagent.log'
NETAGENT_DOCKER_ERROR = ('This image cannot run NetAgent: it has no service that starts it. '
                         'Update the container to a current NFA image (see NetAgent in DOCKER.md).')

def netagent_in_container():
    return os.path.exists('/.dockerenv')

def netagent_container_ready():
    return netagent_in_container() and os.path.isfile(NETAGENT_SUPERVISOR)

def netagent_process_alive():
    """Whether the NetAgent the container started is still there."""
    try:
        with open(NETAGENT_SUPERVISOR_PID) as handle:
            pid = int(handle.read().strip())
        os.kill(pid, 0)
    except PermissionError:
        return True   # it runs as another user: it is there
    except (OSError, ValueError):
        return False
    return True

def netagent_directory():
    return os.path.join(os.path.expanduser('~' + nfa_user), 'netagent')

def netagent_foreign_unit():
    """The program netagent.service starts when that is not the NetAgent of
    this page ('' otherwise): a NetAgent installed somewhere else, which an
    install here would not update and a removal here would take away."""
    if netagent_in_container():
        return ''
    try:
        if web_root not in sys.path:
            sys.path.insert(0, web_root)
        import netagent_setup
        # The unit systemd takes under that name: one a package left outside
        # /etc/systemd/system is that service as well.
        unit = netagent_setup.installed_unit(NETAGENT_UNIT)
        if not unit or not os.access(unit, os.R_OK):
            return ''
        if netagent_setup.unit_runs(NETAGENT_UNIT, netagent_directory()):
            return ''
        return (netagent_setup.unit_executable(NETAGENT_UNIT) or 'another program')[:300]
    except Exception:
        return ''

def netagent_foreign_error(program):
    return ('netagent.service runs ' + program + ', not ' + netagent_directory() + '/netagent. '
            'That NetAgent was not installed from this page: update or remove it where it is '
            'installed. Nothing was changed.')

def netagent_port():
    """The port NetAgent's web UI listens on: NETAGENT_WEB_PORT of the
    netagent.conf it loads, 8787 when that sets none. Only that line is read."""
    home = os.path.expanduser('~' + nfa_user)
    try:
        found = _as_service(
            ['/usr/bin/bash', '-c',
             'for f in "$@"; do [ -f "$f" ] || continue; '
             'grep -E "^[[:space:]]*(export[[:space:]]+)?NETAGENT_WEB_PORT[[:space:]]*=" "$f" | tail -n 1; '
             'break; done',
             '--', '/etc/netagent/netagent.conf', os.path.join(home, '.netagent', 'netagent.conf')],
            timeout=10)
        value = (found.stdout or '').partition('=')[2].strip().strip('\'"')
        if re.fullmatch(r'[0-9]{1,5}', value) and 0 < int(value) < 65536:
            return int(value)
    except Exception:
        pass
    return 8787

def netagent_state():
    """What is installed and whether the service runs; never raises."""
    directory = netagent_directory()
    state = {'directory': directory, 'installed': False, 'version': '', 'service': 'unknown',
             'unit': os.path.exists(NETAGENT_UNIT), 'port': netagent_port(), 'checkout': False}
    foreign = netagent_foreign_unit()
    if foreign:
        state['foreign'] = foreign
        state['unit'] = True  # also one a package left outside /etc/systemd/system
    try:
        probe = _as_service(['/usr/bin/bash', '-c',
                             'cd "$1" 2>/dev/null && [ -f netagent ] && [ -f netagent_part2.py ] || exit 3; '
                             'NO_COLOR=1 python3 ./netagent --version 2>/dev/null | tail -n 1',
                             '--', directory], timeout=60)
        if probe.returncode == 0:
            state['installed'] = True
            # A git checkout is updated by NetAgent itself, not from an archive.
            state['checkout'] = _as_service(
                ['/usr/bin/bash', '-c', '[ -e "$1/.git" ]', '--', directory], timeout=10
            ).returncode == 0
            line = (probe.stdout or '').strip().splitlines()[-1:] or ['']
            # "netagent 1.4.21 sha256 76a5...": newer ones add what they are made of
            version = re.match(r'netagent ([A-Za-z0-9._+-]{1,40})(?!\S)', line[0])
            if version:
                state['version'] = version.group(1)
    except Exception:
        pass
    if netagent_in_container():
        # "Installed as a service" is the mark an install leaves for the
        # container; a volume on the directory is what keeps NetAgent.
        try:
            state['unit'] = _as_service(
                ['/usr/bin/bash', '-c', '[ -e "$1/.nfa-service/enabled" ]', '--', directory],
                timeout=10).returncode == 0
        except Exception:
            state['unit'] = False
        state['service'] = 'active' if netagent_process_alive() else 'inactive'
        state['container'] = True
        state['volume'] = inplace_update_is_mounted(directory)
        return state
    try:
        active = subprocess.run(['systemctl', 'is-active', 'netagent'],
                                capture_output=True, text=True, timeout=10)
        word = (active.stdout or '').strip().splitlines()[:1]
        if word and re.fullmatch(r'[a-z-]{1,20}', word[0]):
            state['service'] = word[0]
    except Exception:
        pass
    return state

if action == 'netagent-status':
    if netagent_in_container() and not netagent_container_ready():
        print(json.dumps({'success': True, 'docker': True, 'installed': False,
                          'error': NETAGENT_DOCKER_ERROR}))
        sys.exit(0)
    print(json.dumps(dict(netagent_state(), success=True, docker=False)))
    sys.exit(0)

# ─── Action: install or upgrade NetAgent from an uploaded archive ───
if action == 'netagent-install':
    raw_archive = post_data.get('path')
    archive = raw_archive.strip() if isinstance(raw_archive, str) else ''
    if netagent_in_container() and not netagent_container_ready():
        cleanup_uploaded_tarball(archive)
        print(json.dumps({'success': False, 'docker': True, 'error': NETAGENT_DOCKER_ERROR}))
        sys.exit(0)
    # Only the buffer the upload action of this CGI wrote: the path goes into
    # the job script.
    if not re.fullmatch(r'/tmp/nfa-upload-src\.[A-Za-z0-9]{6}\.tar\.gz', archive):
        print(json.dumps({'success': False, 'error': 'Upload the NetAgent archive first.'}))
        sys.exit(0)
    foreign = netagent_foreign_unit()
    if foreign:
        cleanup_uploaded_tarball(archive)
        print(json.dumps({'success': False, 'error': netagent_foreign_error(foreign)}))
        sys.exit(0)
    home_dir = os.path.expanduser('~' + nfa_user)
    state_dir = os.path.join(home_dir, '.nfa-state')
    try:
        prepared = subprocess.run(['sudo', '-u', nfa_user, 'mkdir', '-p', state_dir],
                                  capture_output=True, text=True, timeout=10)
        if prepared.returncode != 0:
            raise RuntimeError('Could not prepare the state directory of the install')
        if web_root not in sys.path:
            sys.path.insert(0, web_root)
        import netagent_setup
    except Exception as exc:
        cleanup_uploaded_tarball(archive)
        print(json.dumps({'success': False, 'error': str(exc)[:200]}))
        sys.exit(0)
    script_path = os.path.join(state_dir, 'netagent-run.sh')
    log_path = os.path.join(state_dir, 'netagent.log')
    try:
        with setup_job_start_guard():
            job_id, job_error = reserve_background_job(state_dir, 'netagent', log_path)
    except Exception as exc:
        cleanup_uploaded_tarball(archive)
        print(json.dumps({'success': False, 'error': 'Could not reserve the install: ' + str(exc)[:160]}))
        sys.exit(0)
    if job_error:
        cleanup_uploaded_tarball(archive)
        print(json.dumps({'success': False, 'conflict': True, 'error': job_error}))
        sys.exit(0)
    try:
        script = netagent_setup.render_install_script(
            archive=archive, log=log_path,
            helper=os.path.join(web_root, 'netagent_setup.py'),
            destination=netagent_directory(),
            active=os.path.join(state_dir, 'netagent.active'),
            pid=os.path.join(state_dir, 'netagent.pid'), job=job_id, unit=NETAGENT_UNIT,
            supervisor_pid=NETAGENT_SUPERVISOR_PID if netagent_in_container() else '',
            service_log=NETAGENT_SERVICE_LOG if netagent_in_container() else '')
        w = subprocess.run(['sudo', '-u', nfa_user, 'tee', script_path],
                           input=script, capture_output=True, text=True, timeout=10)
        if w.returncode != 0:
            raise RuntimeError('Could not stage the install script')
        # A unit of its own, as for the NFA update: the job outlives this request.
        launch = ('if sudo systemd-run --no-block --collect '
                  '--uid=' + shlex.quote(nfa_user) + ' '
                  '--setenv=HOME=' + shlex.quote(home_dir) + ' '
                  '/bin/bash ' + shlex.quote(script_path) + ' 2>/dev/null; then :; '
                  'else nohup setsid /bin/bash ' + shlex.quote(script_path) + ' >/dev/null 2>&1 & fi')
        launcher = subprocess.Popen(['sudo', '-u', nfa_user, 'bash', '-c', launch],
                                    start_new_session=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            launcher_rc = launcher.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            launcher_rc = None
        if launcher_rc not in (None, 0):
            raise RuntimeError('The install could not be started')
        record_pending_upload(archive, 'netagent', job_id)
        print(json.dumps({'success': True, 'message': 'NetAgent install started', 'job_id': job_id}))
    except Exception as exc:
        release_background_job(state_dir, 'netagent', job_id)
        cleanup_uploaded_tarball(archive)
        print(json.dumps({'success': False, 'error': str(exc)[:200]}))
    sys.exit(0)

# ─── Action: tail the log of the NetAgent install ───
if action == 'netagent-log':
    state_dir = os.path.join(os.path.expanduser('~' + nfa_user), '.nfa-state')
    display, exit_code, ok, log_job_id, status = follow_job(
        state_dir, 'netagent', os.path.join(state_dir, 'netagent.log'))
    if status['done'] and not status['running']:
        cleanup_pending_upload('netagent', log_job_id)
    print(json.dumps({'success': True, 'done': status['done'], 'ok': ok and status['done'],
                      'running': status['running'], 'job_id': status['job_id'],
                      'exit_code': exit_code if status['done'] else None, 'log': display}))
    sys.exit(0)

# ─── Action: stop NetAgent and remove its service; its files and settings stay ───
if action == 'netagent-uninstall':
    if netagent_in_container() and not netagent_container_ready():
        print(json.dumps({'success': False, 'docker': True, 'error': NETAGENT_DOCKER_ERROR}))
        sys.exit(0)
    if post_data.get('confirm') is not True:
        print(json.dumps({'success': False, 'error': 'Removing the service has to be confirmed.'}))
        sys.exit(0)
    if netagent_in_container():
        # Take the mark away first, so that the container does not start
        # NetAgent again, then end the one that runs.
        try:
            stopped = _as_service(['/usr/bin/bash', '-c',
                                   'rm -f -- "$1/.nfa-service/enabled" "$1/.nfa-service/restart" || exit 1; '
                                   'pid=$(cat "$2" 2>/dev/null || true); '
                                   '[ -z "$pid" ] || kill "$pid" 2>/dev/null; exit 0',
                                   '--', netagent_directory(), NETAGENT_SUPERVISOR_PID], timeout=30)
            failed = stopped.returncode != 0
        except Exception:
            failed = True
        if failed:
            print(json.dumps({'success': False, 'error': 'NetAgent could not be stopped.'}))
            sys.exit(0)
        for _ in range(20):
            if not netagent_process_alive():
                break
            time.sleep(0.5)
        print(json.dumps(dict(netagent_state(), success=True, docker=False,
                              message='NetAgent was stopped and is not started again. Its files in '
                                      + netagent_directory() + ' were kept.')))
        sys.exit(0)
    foreign = netagent_foreign_unit()
    if foreign:
        print(json.dumps({'success': False, 'error': netagent_foreign_error(foreign)}))
        sys.exit(0)
    try:
        removed = _as_service(['/usr/bin/bash', '-c',
                               'sudo -n systemctl disable --now netagent 2>&1; '
                               'sudo -n rm -f -- "$1" 2>&1 && sudo -n systemctl daemon-reload 2>&1',
                               '--', NETAGENT_UNIT], timeout=90)
        output = ((removed.stdout or '') + (removed.stderr or '')).strip()
    except Exception as exc:
        removed, output = None, str(exc)
    if removed is None or removed.returncode != 0 or os.path.exists(NETAGENT_UNIT):
        print(json.dumps({'success': False,
                          'error': 'The service could not be removed: ' + (output[-300:] or 'no output')}))
        sys.exit(0)
    print(json.dumps(dict(netagent_state(), success=True, docker=False,
                          message='The service was stopped and removed. NetAgent\'s files in '
                                  + netagent_directory() + ' and its settings in /etc/netagent were kept.')))
    sys.exit(0)

def cron_command(parts):
    """Command token of a system-crontab line: first token after the user
    field that is not a NAME=value environment assignment (install.sh may
    prefix the command with env vars, e.g. NFA_MONITOR_LOCK_WAIT_SECONDS)."""
    for tok in parts[6:]:
        if '=' not in tok:
            return tok
    return ''


# ─── Action: Read cron schedules for nfa (auto-run) and get-conf (config collection) ───
def read_schedules():
    """The cron file, and the expressions of the collection and of get-conf in it."""
    cron_file = '/etc/cron.d/nfa' if os.path.exists('/etc/cron.d/nfa') else '/etc/crontab'
    nfa_expr = ''
    getconf_expr = ''
    try:
        with open(cron_file) as f:
            for line in f:
                if line.lstrip().startswith('#'):
                    continue
                parts = line.split()
                if len(parts) >= 7 and cron_command(parts) == '/usr/local/bin/nfa':
                    nfa_expr = ' '.join(parts[:5])
                elif len(parts) >= 7 and cron_command(parts) == '/usr/local/bin/get-conf':
                    getconf_expr = ' '.join(parts[:5])
    except Exception:
        pass
    return cron_file, nfa_expr, getconf_expr

def settings_in_force():
    """The settings that a backup names, with the values that count now, to compare two states."""
    stored = read_conf()
    values = dict(NFA_PREF_DEFAULTS)
    values.update((key, stored[key]) for key in NFA_PREF_KEYS if key in stored)
    values.update((key, value) for key, value in zip(('NFA_CRON', 'GETCONF_CRON'), read_schedules()[1:]) if value)
    return {key: same_setting(value) for key, value in values.items()}

def same_setting(value):
    """A backup writes "on" and "1" as true: the same setting, not a changed one."""
    word = value.strip().casefold()
    return 'true' if word in ('true', '1', 'yes', 'y', 'on') else 'false' if word in CABLE_CHECK_OFF_VALUES else value

def schedules_answer():
    cron_file, nfa_expr, getconf_expr = read_schedules()

    def _mins(e):
        if e == CRON_OFF:
            return 0
        m = re.match(r'^\*/(\d+) \* \* \* \*$', e)
        return int(m.group(1)) if m else None

    def _hours(e):
        if e == CRON_OFF:
            return 0
        m = re.match(r'^0 \*/(\d+) \* \* \*$', e)
        if m:
            return int(m.group(1))
        return 24 if e == '0 0 * * *' else None

    try:
        fabric_scan_seconds = int(read_conf().get('FABRIC_SCAN_MIN_INTERVAL_SECONDS', 300))
    except Exception:
        fabric_scan_seconds = 300
    return {'success': True, 'cron_file': cron_file,
            'nfa_minutes': _mins(nfa_expr), 'nfa_cron': nfa_expr,
            'getconf_hours': _hours(getconf_expr), 'getconf_cron': getconf_expr,
            'fabric_scan_seconds': fabric_scan_seconds}

if action == 'get-schedules':
    ensure_configuration_lock()
    print(json.dumps(schedules_answer()))
    sys.exit(0)

# ─── Action: Change cron schedules (presets only) + persist to nfa.conf ───
if action == 'set-schedules':
    ensure_configuration_lock()
    NFA_PRESETS = {0: CRON_OFF, 5: '*/5 * * * *', 10: '*/10 * * * *', 15: '*/15 * * * *', 20: '*/20 * * * *', 30: '*/30 * * * *'}
    GETCONF_PRESETS = {0: CRON_OFF, 6: '0 */6 * * *', 12: '0 */12 * * *', 24: '0 0 * * *'}
    # The page sends what was changed on it. Keep the stored schedule of the others.
    chosen = {}
    for field, key, presets in (('nfa_minutes', 'NFA_CRON', NFA_PRESETS), ('getconf_hours', 'GETCONF_CRON', GETCONF_PRESETS)):
        if field not in post_data:
            continue
        try:
            interval = int(post_data.get(field))
        except Exception:
            print(json.dumps({'success': False, 'error': 'Invalid interval'}))
            sys.exit(0)
        if interval not in presets:
            print(json.dumps({'success': False, 'error': 'Unsupported interval'}))
            sys.exit(0)
        chosen[key] = presets[interval]
    nfa_cron = chosen.get('NFA_CRON')
    getconf_cron = chosen.get('GETCONF_CRON')
    schedule_conf = {}
    if post_data.get('fabric_scan_seconds') is not None:
        try:
            fabric_scan_seconds = int(post_data.get('fabric_scan_seconds'))
        except Exception:
            fabric_scan_seconds = None
        if fabric_scan_seconds not in FABRIC_SCAN_INTERVALS:
            print(json.dumps({'success': False, 'error': 'Unsupported fabric scan interval'}))
            sys.exit(0)
        schedule_conf['FABRIC_SCAN_MIN_INTERVAL_SECONDS'] = fabric_scan_seconds
    if not all(map(valid_cron_schedule, chosen.values())):
        print(json.dumps({'success': False, 'error': 'Generated cron schedule failed validation'}))
        sys.exit(0)
    cron_file = '/etc/cron.d/nfa' if os.path.exists('/etc/cron.d/nfa') else '/etc/crontab'
    try:
        with open(cron_file) as f:
            orig = f.readlines()
    except Exception as e:
        print(json.dumps({'success': False, 'error': 'Cannot read ' + cron_file + ': ' + str(e)}))
        sys.exit(0)
    # Rebuild only the nfa + get-conf lines (preserve every other line byte-for-byte).
    out = []
    found_nfa = nfa_cron is None
    found_getconf = getconf_cron is None
    for line in orig:
        parts = line.split()
        if nfa_cron and (not line.lstrip().startswith('#')) and len(parts) >= 7 and cron_command(parts) == '/usr/local/bin/nfa':
            out.append(nfa_cron + ' ' + ' '.join(parts[5:]) + '\n')
            found_nfa = True
        elif getconf_cron and (not line.lstrip().startswith('#')) and len(parts) >= 7 and cron_command(parts) == '/usr/local/bin/get-conf':
            out.append(getconf_cron + ' ' + ' '.join(parts[5:]) + '\n')
            found_getconf = True
        else:
            out.append(line)
    if not found_nfa or not found_getconf:
        missing = []
        if not found_nfa:
            missing.append('/usr/local/bin/nfa')
        if not found_getconf:
            missing.append('/usr/local/bin/get-conf')
        print(json.dumps({
            'success': False,
            'error': 'Required cron entry is missing: ' + ', '.join(missing) +
                     '. Run install.sh to repair the schedule file.'
        }))
        sys.exit(0)
    new_content = ''.join(out)
    try:
        if chosen and not install_text_as_root(new_content, cron_file, '.cron.setup.tmp', '644'):
            rolled_back = install_text_as_root(
                ''.join(orig), cron_file, '.cron.setup.rollback.tmp', '644'
            )
            error = ('Could not update cron file; original cron was restored'
                     if rolled_back else
                     'Could not update cron file and automatic cron rollback failed')
            print(json.dumps({'success': False, 'error': error}))
            sys.exit(0)
        # cron counts. A line that somebody changed there goes to nfa.conf too, or the
        # next update puts the old schedule back.
        in_cron = {key: value for key, value in zip(('NFA_CRON', 'GETCONF_CRON'), read_schedules()[1:])
                   if value and valid_cron_schedule(value)}
        conf_status = write_conf(dict(in_cron, **chosen, **schedule_conf))
        if conf_status is not True:
            if not chosen:
                error = 'Failed to write config' if conf_status is False else WRITE_CONF_DIVERGED_ERROR
            elif conf_status is False:
                # /etc/nfa.conf was safely restored to the old schedule, so
                # roll the live cron back too to keep the two in sync.
                rolled_back = install_text_as_root(
                    ''.join(orig), cron_file, '.cron.rollback.tmp', '644'
                )
                error = ('Cron updated but config persistence failed; cron was rolled back'
                         if rolled_back else
                         'Cron updated but config persistence failed, and automatic cron rollback failed')
            else:
                # conf_status is None: /etc/nfa.conf may already hold the NEW
                # schedule. Leave the live cron on the new schedule so the two
                # stay consistent instead of re-introducing a cron/conf split
                # that the next install.sh would silently resolve toward conf.
                error = ('Schedule applied to cron but config persistence was uncertain; '
                         'the live cron was left on the new schedule to match /etc/nfa.conf. '
                         'Run install.sh to reconcile if needed.')
            print(json.dumps({'success': False, 'error': error}))
            sys.exit(0)
        print(json.dumps(schedules_answer()))
    except Exception as e:
        print(json.dumps({'success': False, 'error': str(e)}))
    sys.exit(0)

# ─── Action: Read notifications.yaml (Slack/alerting config) ───
if action == 'get-notifications':
    import yaml
    notif_yaml = os.path.join(nfa_dir, 'notifications.yaml')
    snapshot = service_safe_read(notif_yaml)
    if not snapshot.get('success'):
        print(json.dumps({'success': False,
                          'error': 'Cannot read notifications.yaml: ' +
                                   str(snapshot.get('error', 'safe read failed'))[:300]}))
        sys.exit(0)
    exists = bool(snapshot.get('exists'))
    cfg = {}
    revision = snapshot['revision']
    if exists:
        try:
            cfg = yaml.safe_load(snapshot.get('content', '')) or {}
        except Exception as e:
            print(json.dumps({'success': False, 'error': 'Cannot parse notifications.yaml: ' + str(e)}))
            sys.exit(0)
    if not isinstance(cfg, dict):
        print(json.dumps({'success': False, 'error': 'notifications.yaml must contain a mapping'}))
        sys.exit(0)
    for section in ('notifications', 'thresholds', 'alert_types', 'alert_strategy', 'frequency'):
        if section in cfg and cfg[section] is not None and not isinstance(cfg[section], dict):
            print(json.dumps({'success': False, 'error': section + ' must be a mapping in notifications.yaml'}))
            sys.exit(0)
    n = cfg.get('notifications') or {}
    if 'slack' in n and n['slack'] is not None and not isinstance(n['slack'], dict):
        print(json.dumps({'success': False, 'error': 'notifications.slack must be a mapping'}))
        sys.exit(0)
    slack = n.get('slack') or {}
    thr = cfg.get('thresholds') or {}
    for subsection in ('network', 'hardware', 'system'):
        if subsection in thr and thr[subsection] is not None and not isinstance(thr[subsection], dict):
            print(json.dumps({'success': False, 'error': 'thresholds.' + subsection + ' must be a mapping'}))
            sys.exit(0)
    net = thr.get('network') or {}
    hw = thr.get('hardware') or {}
    sysd = thr.get('system') or {}
    at = cfg.get('alert_types') or {}
    strat = cfg.get('alert_strategy') or {}
    freq = cfg.get('frequency') or {}
    out = {
        'enabled': bool(n.get('enabled', False)),
        'server_url': n.get('server_url', '') or '',
        'slack_enabled': bool(slack.get('enabled', False)),
        'webhook': slack.get('webhook', '') or '',
        'channel': slack.get('channel', '#nfa') or '#nfa',
        'mode': re.sub(r'[-\s]+', '_', str(strat.get('mode') or 'summary').strip().lower()),
        'min_interval': freq.get('min_interval_minutes', 30),
        't_hardware': bool(at.get('hardware_alerts', True)),
        't_network': bool(at.get('network_alerts', True)),
        't_system': bool(at.get('system_alerts', True)),
        't_topology': bool(at.get('topology_alerts', True)),
        't_log': bool(at.get('log_alerts', True)),
        'thresholds': {
            'bgp': net.get('bgp_down_minutes', 5),
            'flap_warn': net.get('link_flaps_per_hour', 10),
            'flap_crit': net.get('link_flaps_critical', 20),
            'optical': net.get('optical_power_margin', 3),
            'cpu': hw.get('cpu_temp_critical', 85),
            'asic': hw.get('asic_temp_critical', 105),
            'disk': sysd.get('disk_usage_critical', 95),
        },
    }
    print(json.dumps({'success': True, 'exists': exists, 'notifications': out,
                      'revision': revision}))
    sys.exit(0)

# ─── Action: Write notifications.yaml (preserve unrelated keys; UI-managed) ───
if action == 'set-notifications':
    notif_yaml = os.path.join(nfa_dir, 'notifications.yaml')
    expected_revision = post_data.get('expected_revision', post_data.get('revision'))
    if expected_revision is not None and not isinstance(expected_revision, str):
        print(json.dumps({'success': False, 'error': 'revision must be a string'}))
        sys.exit(0)
    payload = dict(post_data)
    payload.pop('action', None)
    payload.pop('revision', None)
    payload.pop('expected_revision', None)
    response = service_atomic_write(
        'save-notifications', notif_yaml, json.dumps(payload),
        expected_revision=expected_revision,
    )
    print(json.dumps(response))
    sys.exit(0)

# ─── Action: Send a test Slack message to confirm the webhook works ───
if action == 'test-alert':
    webhook = str(post_data.get('webhook', '') or '').strip()
    channel = str(post_data.get('channel', '') or '').strip()
    if not webhook:
        try:
            import yaml
            notification_snapshot = service_safe_read(
                os.path.join(nfa_dir, 'notifications.yaml')
            )
            if not notification_snapshot.get('success'):
                raise RuntimeError(notification_snapshot.get('error', 'safe read failed'))
            c = yaml.safe_load(notification_snapshot.get('content', '')) or {}
            webhook = (((c.get('notifications') or {}).get('slack') or {}).get('webhook') or '').strip()
        except Exception:
            pass
    if not webhook.startswith('https://hooks.slack.com/'):
        print(json.dumps({'success': False, 'error': 'Enter a valid Slack webhook URL (https://hooks.slack.com/…) first.'}))
        sys.exit(0)
    import urllib.request
    # cron sends the alerts and takes the proxy of a company network from
    # /etc/environment. The web service does not read that file: the test failed
    # where the alerts arrived.
    try:
        with open('/etc/environment', encoding='utf-8') as environment:
            for name, value in re.findall(
                    r'(?im)^\s*(?:export\s+)?((?:https|no)_proxy)=["\']?([^"\'#\n]*)', environment.read()):
                os.environ.setdefault(name, value.strip())
    except (OSError, ValueError):
        pass
    payload = {'text': ':white_check_mark: NFA test alert — your Slack webhook is working.'}
    if channel:
        payload['channel'] = channel
    try:
        req = urllib.request.Request(webhook, data=json.dumps(payload).encode(),
                                     headers={'Content-Type': 'application/json'})
        resp = urllib.request.urlopen(req, timeout=10)
        code = resp.getcode()
        if code == 200:
            print(json.dumps({'success': True}))
        else:
            print(json.dumps({'success': False, 'error': 'Slack returned HTTP ' + str(code)}))
    except Exception as e:
        print(json.dumps({'success': False, 'error': 'Send failed: ' + str(e)[:200]}))
    sys.exit(0)

def config_bundle(include_key, before_restore=False):
    """The configuration as it is now, as a bundle: (bytes, members, whether a key is in it, secret members, what was left out).

    ``before_restore``: the copy that a restore keeps of what it replaces. A file that this
    release would refuse is in it as unreadable/NAME, so that the others can be restored, and
    a key that is missing or damaged is no error. What a restore of it will not bring back is named.
    """
    import io, tarfile
    wanted = [('devices.yaml', nfa_dir), ('tracking.yaml', nfa_dir),
              ('bmc.yaml', nfa_dir),
              ('topology.dot', nfa_dir),
              ('topology_config.yaml', nfa_dir), ('notifications.yaml', nfa_dir),
              ('display-aliases.json', web_root)]
    buf = io.BytesIO()
    added = []
    left_out = []
    has_key = False
    sensitive_files = []
    ensure_backup_locks()
    if include_key:
        ensure_ssh_key_lock()
    backup_tools = load_backup_import_helper('nfa_backup_tools')
    # Native and Docker installs intentionally expose several config files
    # through symlinks. Read their resolved bytes under a managed root and
    # create regular tar members; path-based archive insertion would preserve
    # the link itself and produce a bundle the fail-closed importer rejects.
    config_files = backup_tools.collect_managed_config_files(
        wanted, (nfa_dir, web_root)
    )
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        for fn, content in config_files:
            # A new deployment's inventory has an empty device map. Restore
            # rejects a bundle that carries one (this release and 4.2.x), so
            # that file is left out and reported; the rest is still exported
            # and a restore leaves the target's inventory as it is.
            if fn == 'devices.yaml':
                try:
                    inventory = backup_tools._load_yaml_mapping(content.decode('utf-8'), fn)
                except Exception:
                    inventory = None
                if (isinstance(inventory, dict)
                        and isinstance(inventory.get('devices'), dict)
                        and not inventory['devices']):
                    left_out.append('devices.yaml was left out of the bundle: it has no devices.')
                    continue
            # Never return a successful bundle that this same release will
            # reject during restore. This catches hand-edited/legacy drift
            # across every managed config, not only display aliases.
            try:
                backup_tools.validate_config_for_bundle(
                    fn, content, nfa_dir=nfa_dir
                )
            except Exception as exc:
                if not before_restore:
                    raise
                left_out.append(f"{fn} cannot be read ({' '.join(str(exc).split())[:160]}) and is in it as unreadable/{fn}.")
                fn = 'unreadable/' + fn
            if fn == 'display-aliases.json' and not before_restore:
                try:
                    aliases_value = json.loads(content.decode('utf-8'))
                    aliases_value = backup_tools.validate_display_aliases(aliases_value)
                    content = (json.dumps(
                        aliases_value, indent=2, ensure_ascii=False
                    ) + '\n').encode('utf-8')
                except Exception as exc:
                    raise RuntimeError('display-aliases.json is invalid: ' + str(exc)) from exc
            backup_tools.add_regular_tar_member(tar, fn, content, mode=0o600)
            added.append(fn)
            if fn == 'notifications.yaml':
                try:
                    import yaml
                    notification_cfg = yaml.safe_load(content.decode('utf-8')) or {}
                    webhook = (((notification_cfg.get('notifications') or {}).get('slack') or {}).get('webhook') or '')
                    if webhook:
                        sensitive_files.append('notifications.yaml (Slack webhook)')
                except Exception:
                    # The importer validates this file on restore.  If it is
                    # malformed, conservatively mark it sensitive here.
                    sensitive_files.append('notifications.yaml (unparsed)')
        # The Inventory design in use of each kind, as the Inventory page
        # stores it. A restore older than these entries skips them.
        # They are an addition: a bundle without them is still a bundle.
        try:
            if web_root not in sys.path:
                sys.path.insert(0, web_root)
            import inventory_bundle
            designs = inventory_bundle.collect_active(INVENTORY_STATE_DIR, warnings=left_out)
        except BlockingIOError:
            raise RuntimeError('Inventory activation is in progress. Retry the backup when it finishes.')
        except Exception as exc:
            designs = []
            left_out.append('The Inventory designs were left out of the bundle: ' + str(exc)[:200])
        for kind, design in designs:
            backup_tools.add_regular_tar_member(
                tar, inventory_bundle.member_name(kind), design, mode=0o600
            )
            added.append(inventory_bundle.member_name(kind))
        # Collector SSH key (private + public). Opt-in — makes the bundle SECRET, but lets a
        # restore reach the switches immediately (true "move to another host" bundle).
        if include_key:
            for key_name in ('id_ed25519', 'id_rsa'):
                kp = os.path.expanduser('~%s/.ssh/%s' % (nfa_user, key_name))
                r = subprocess.run(['sudo', '-u', nfa_user, 'cat', kp], capture_output=True, timeout=5)
                if r.returncode == 0 and b'PRIVATE KEY' in r.stdout:
                    derived = subprocess.run(
                        ['sudo', '-u', nfa_user, 'ssh-keygen', '-y', '-f', kp],
                        capture_output=True, timeout=10
                    )
                    if derived.returncode != 0 or not derived.stdout.strip():
                        if before_restore:
                            left_out.append(f'~/.ssh/{key_name} is damaged and not in it.')
                            continue
                        raise RuntimeError('Could not validate/derive public key for ' + key_name)
                    backup_tools.add_regular_tar_member(
                        tar, 'ssh/%s' % key_name, r.stdout, mode=0o600
                    )
                    added.append('ssh/%s' % key_name); has_key = True
                    sensitive_files.append('ssh/%s (private key)' % key_name)
                    # Derive instead of trusting a possibly missing/stale .pub.
                    public_bytes = derived.stdout.strip() + b'\n'
                    backup_tools.add_regular_tar_member(
                        tar, 'ssh/%s.pub' % key_name, public_bytes, mode=0o644
                    )
                    added.append('ssh/%s.pub' % key_name)
                    break
            if not has_key and not before_restore:
                # The key was explicitly requested; a silent keyless bundle
                # only surfaces on the destination host when the collector
                # cannot reach any switch. Fail loudly with an actionable hint.
                raise RuntimeError(
                    'No collector private key (id_ed25519 or id_rsa) was found to '
                    'include; generate or import a key in the SSH Keys step first, or '
                    'untick "Include the collector SSH key".')
        # Portable preferences from /etc/nfa.conf: ONLY tunable knobs (schedules, parallelism,
        # toggles, AI provider/model). Deliberately excludes host paths/identity (NFA_DIR,
        # NFA_USER, WEB_ROOT, *_DIR, DHCP_*, DISCOVERY_RANGE) and secrets (AI_API_KEY).
        PREF_KEYS = NFA_PREF_KEYS
        ensure_configuration_lock()
        try:
            conf_lines = open('/etc/nfa.conf').read().splitlines()
        except Exception:
            conf_lines = []
        if conf_lines:
            # The last line of a key counts, so a stored value wins.
            in_force = dict(NFA_PREF_DEFAULTS)
            in_force.update((key, value) for key, value in zip(('NFA_CRON', 'GETCONF_CRON'), read_schedules()[1:]) if value)
            conf_lines = ['%s=%s' % (key, shlex.quote(value)) for key, value in in_force.items()] + conf_lines
        pref_lines = backup_tools.export_preferences(
            conf_lines, PREF_KEYS, valid_cron_schedule, left_out
        )
        if pref_lines:
            pdata = ('# NFA portable preferences — schedules / parallelism / toggles.\n'
                     '# No host paths, no secrets. Re-applied by key on restore.\n'
                     + '\n'.join(pref_lines) + '\n').encode()
            backup_tools.add_regular_tar_member(
                tar, 'prefs/nfa.conf', pdata, mode=0o600
            )
            added.append('prefs/nfa.conf')
    # Count the complete gzip stream, including Inventory designs and the trailer.
    if buf.tell() > backup_tools.MAX_BUNDLE_BYTES:
        limit_mib = backup_tools.MAX_BUNDLE_BYTES / (1024 * 1024)
        raise RuntimeError(
            f'The compressed backup exceeds the {limit_mib:g} MiB restore limit. '
            'Reduce the size of the included files and try again.')
    return buf.getvalue(), added, has_key, sensitive_files, left_out

# ─── Action: Export config bundle (inventory/tracking/topology/notifications) ───
if action == 'backup-export':
    import base64, time as _t
    include_key = post_data.get('include_key', False)
    if not isinstance(include_key, bool):
        print(json.dumps({'success': False, 'error': 'include_key must be true or false'}))
        sys.exit(0)
    try:
        bundle, added, has_key, sensitive_files, left_out = config_bundle(include_key)
    except Exception as e:
        print(json.dumps({'success': False, 'error': 'Bundle failed: ' + str(e)}))
        sys.exit(0)
    if not added:
        print(json.dumps({'success': False,
                          'error': ' '.join(['No config files found to back up.'] + left_out)}))
        sys.exit(0)
    name = ('nfa-backup-%s.tar.gz' if has_key else 'nfa-config-%s.tar.gz') % _t.strftime('%Y%m%d-%H%M%S')
    print(json.dumps({'success': True, 'filename': name, 'files': added, 'has_key': has_key,
                      'sensitive': bool(sensitive_files), 'sensitive_files': sensitive_files,
                      'warnings': left_out,
                      'data': base64.b64encode(bundle).decode()}))
    sys.exit(0)

def inventory_designs(data=None):
    """The designs of the Inventory in a bundle, or without one those in use here, as the page calls them."""
    import base64
    if web_root not in sys.path:
        sys.path.insert(0, web_root)
    import inventory_bundle
    kinds = (inventory_bundle.in_use(INVENTORY_STATE_DIR) if data is None
             else inventory_bundle.kinds_in(base64.b64decode(data, validate=True)))
    return [inventory_bundle.LABELS[kind] for kind in kinds]

# ─── Action: What a restore of this bundle would replace, for the question before it ───
if action == 'backup-inspect':
    try:
        importer = load_backup_import_helper('nfa_backup_inspect')
        found = importer.inspect_bundle(
            post_data.get('data', ''), nfa_dir=nfa_dir, web_root=web_root,
            pref_keys=NFA_PREF_KEYS, validate_cron=valid_cron_schedule)
    except Exception as exc:
        # Designs of the Inventory alone replace nothing: they become versions
        found = {'files': [], 'devices': 0, 'settings': {}, 'key': False, 'clears': [], 'designs_only': True}
        if type(exc).__name__ != 'EmptyBundleError' or not (designs := inventory_designs(post_data['data'])):
            print(json.dumps({'success': False, 'error': 'Backup restore failed: ' + str(exc)[:300]}))
            sys.exit(0)
    else:
        designs = inventory_designs(post_data['data'])
    found['designs'], here = designs, inventory_designs()
    found['designs_new'] = [label for label in designs if label not in here]
    now = settings_in_force()
    found['settings'] = {key: value for key, value in found['settings'].items() if same_setting(value) != now.get(key, '')}
    try:
        import yaml
        with open(os.path.join(nfa_dir, 'devices.yaml'), encoding='utf-8') as current:
            found['devices_now'] = len((yaml.safe_load(current) or {}).get('devices') or ())
    except Exception:
        found['devices_now'] = None
    print(json.dumps({'success': True, **found}))
    sys.exit(0)

# ─── Action: Restore config bundle (upload) — only known config files, no path traversal ───
if action == 'backup-import':
    import base64, importlib.util, time as _t
    b64 = post_data.get('data', '')
    if not b64:
        print(json.dumps({'success': False, 'error': 'No file data'}))
        sys.exit(0)
    designs_only_error = ''
    kept = None
    before = settings_in_force()
    try:
        importer = load_backup_import_helper('nfa_backup_import')
        # What is here now, before it is replaced. A server whose files cannot
        # be copied is one that needs the restore: it goes on when it is asked to.
        importer.inspect_bundle(b64, nfa_dir=nfa_dir, web_root=web_root,
                                pref_keys=NFA_PREF_KEYS, validate_cron=valid_cron_schedule)
        try:
            copy, held, had_key, _sensitive, lacking = config_bundle(True, before_restore=True)
            designs_before = inventory_designs()
            name = 'nfa-before-restore-%s.tar.gz' % _t.strftime('%Y%m%d-%H%M%S')
            kept = {'name': name, 'folder': importer.keep_before_restore(nfa_user, nfa_dir, name, copy), 'lacking': lacking}
        except Exception as exc:
            if post_data.get('without_copy') is not True:
                print(json.dumps({'success': False, 'no_copy': str(exc)[:200],
                                  'error': 'Nothing was changed: what is here now cannot be kept (' + str(exc)[:200] + ')'}))
                sys.exit(0)
            kept = {'error': str(exc)[:200]}
        result = importer.restore_bundle(
            b64, nfa_user=nfa_user, nfa_dir=nfa_dir, web_root=web_root,
            pref_keys=NFA_PREF_KEYS, validate_cron=valid_cron_schedule,
            acquire_lock=ensure_restore_locks,
        )
    except Exception as exc:
        # A host that has Inventory designs and no configuration file to
        # carry exports a bundle of designs only: those are restored below.
        if type(exc).__name__ != 'EmptyBundleError':
            print(json.dumps({'success': False, 'error': 'Backup restore failed: ' + str(exc)[:300]}))
            sys.exit(0)
        designs_only_error = 'Backup restore failed: ' + str(exc)[:300]
        result = {'success': True, 'restored': [], 'keys': [], 'prefs': [], 'cleared_keys': []}
    # The Inventory designs are no part of that transaction: they are added as
    # versions afterwards, and a design that cannot be stored leaves the
    # restored configuration as it is.
    if isinstance(result, dict) and result.get('success'):
        after = settings_in_force()
        result['changed'] = [key for key in NFA_PREF_KEYS if before.get(key, '') != after.get(key, '')]
        for key in ('CABLE_CHECK', 'PUBLIC_EXPORTS'):
            if key in result['changed']:
                result[key.lower()] = says_on(after[key])
        try:
            import base64
            if web_root not in sys.path:
                sys.path.insert(0, web_root)
            import device_locations
            import inventory_bundle
            result['inventory'] = inventory_bundle.restore(
                base64.b64decode(b64, validate=True), INVENTORY_STATE_DIR,
                device_locations.validate_design,
                resolve_locations=device_locations.resolve_locations)
            if designs_only_error and not inventory_bundle.restored_any(result['inventory']):
                raise ValueError('; '.join(result['inventory']) or 'the bundle holds no design')
        except Exception as exc:
            if designs_only_error:
                # Nothing of the archive was taken at all.
                print(json.dumps({'success': False, 'error': designs_only_error
                                  + (' (' + str(exc)[:200] + ')' if result.get('inventory') else '')}))
                sys.exit(0)
            result['inventory'] = ['Inventory designs not restored: ' + str(exc)[:200]]
        if kept:
            if kept.get('name'):
                kept['new'] = [name for name in result.get('restored') or () if name not in held
                               and not any(line.startswith(name + ' ') for line in kept['lacking'])]
                kept['new'] += ['the ' + label for label in inventory_designs() if label not in designs_before]
                if result.get('keys') and not had_key and not any(line.startswith('~/.ssh/') for line in kept['lacking']):
                    kept['new'].append('the SSH key')
            result['kept'] = kept
    print(json.dumps(result))
    sys.exit(0)

# ─── Action: Maintenance — disk usage + count of old update backups ───
if action == 'get-maintenance':
    def _run(cmd):
        """Return probe stdout, or None when the probe failed or timed out."""
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        except Exception:
            return None
        out = r.stdout.strip()
        # du can exit non-zero on partially unreadable trees while still
        # printing a usable total; only an empty failure is a dead probe.
        return out if (r.returncode == 0 or out) else None
    probe_failed = False
    mr = os.path.join(nfa_dir, 'monitor-results')
    # monitor-results is group-readable by www-data ($USER:www-data, 775/664), so du runs directly
    # as the CGI user. (Going through `sudo -u NFA_USER du` fails: du is not in the sudoers
    # whitelist, which only allows bash/ssh/tee/etc.)
    mon_mb = 0
    if os.path.isdir(mr):
        mon = _run(['du', '-sm', mr])
        if mon and mon.split() and mon.split()[0].isdigit():
            mon_mb = int(mon.split()[0])
        else:
            # null instead of a silent zero so the UI cannot show "0 MB used"
            # for a probe that never answered.
            mon_mb = None
            probe_failed = True
    info = _run(['sudo', '-n', '-u', nfa_user, '/usr/bin/bash', '-c',
                 'shopt -s nullglob; f=(); for d in ~/nfa-backup-*; do '
                 '[ -d "$d" ] && [ -s "$d/COMPLETE" ] && f+=("$d"); done; '
                 'echo -n "${#f[@]} "; if [ ${#f[@]} -gt 0 ]; then '
                 'du -scm "${f[@]}" 2>/dev/null | tail -1 | cut -f1; else echo 0; fi'])
    parts = info.split() if info else []
    if len(parts) >= 1 and parts[0].isdigit():
        bk_count = int(parts[0])
        bk_mb = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    else:
        bk_count = None
        bk_mb = None
        probe_failed = True
    disk = _run(['bash', '-c', 'df -h ' + shlex.quote(nfa_dir) +
                 " | tail -1 | awk '{print $4\" free of \"$2\" (\"$5\" used)\"}'"])
    if not disk:
        disk = None
        probe_failed = True
    print(json.dumps({'success': True, 'monitor_mb': mon_mb,
                      'backup_count': bk_count, 'backup_mb': bk_mb, 'disk': disk,
                      'probe_failed': probe_failed}))
    sys.exit(0)

# ─── Action: Purge old update backups (~/nfa-backup-*) — safe, service-user owned only ───
if action == 'purge-data':
    if post_data.get('target') != 'update_backups':
        print(json.dumps({'success': False, 'error': 'Unknown purge target'}))
        sys.exit(0)
    try:
        r = subprocess.run(['sudo', '-n', '-u', nfa_user, '/usr/bin/bash', '-c',
                            'set -o pipefail; state="$HOME/.nfa-state"; if [ -d "$state/update.active" ]; then '
                            'echo "ACTIVE"; exit 75; fi; shopt -s nullglob; f=(); '
                            'for d in ~/nfa-backup-*; do [ -d "$d" ] && [ -s "$d/COMPLETE" ] && f+=("$d"); done; '
                            'n=${#f[@]}; m=0; if [ $n -gt 0 ]; then '
                            'm=$(du -scm "${f[@]}" 2>/dev/null | tail -1 | cut -f1) || exit 2; '
                            'rm -rf -- "${f[@]}" || exit 3; fi; echo "$n ${m:-0}"'],
                           capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        # du + rm over several multi-GB backups can exceed 120s on slow disks.
        # subprocess only SIGKILLs the direct child (sudo), which does not relay
        # the signal, so the rm -rf keeps running detached. Report that instead
        # of dying with a traceback (which would send an empty body).
        print(json.dumps({'success': False, 'error':
                          'Purge is taking longer than 120s and is continuing in the background; '
                          'refresh Maintenance in a moment to see the remaining size.'}))
        sys.exit(0)
    if r.returncode == 75:
        print(json.dumps({'success': False, 'error': 'An update is active; completed backups were not removed.'}))
        sys.exit(0)
    if r.returncode != 0:
        print(json.dumps({'success': False, 'error': 'Backup purge failed: ' + (r.stderr or r.stdout or '').strip()[:200]}))
        sys.exit(0)
    parts = (r.stdout or '').split()
    n = int(parts[0]) if len(parts) >= 1 and parts[0].isdigit() else 0
    mb = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    print(json.dumps({'success': True, 'removed': n, 'freed_mb': mb,
                      'scope': 'completed_update_backups'}))
    sys.exit(0)

# ─── Action: Generate new key + distribute with password ───
password = post_data.get('password', '')

if (not isinstance(password, str) or not password or len(password) > 1024
        or any(char in password for char in ('\x00', '\r', '\n'))):
    print(json.dumps({'success': False, 'error': 'Password is required'}))
    sys.exit(0)

# Validate the full selection before creating a key or contacting any device.
# Read after acquiring the lock: a preceding fan-out may have kept us waiting
# while the user changed the inventory.
try:
    ensure_ssh_key_lock()
except Exception as exc:
    print(json.dumps({'success': False, 'error': str(exc)}))
    sys.exit(0)
all_devices, load_error = load_devices(devices_yaml)
if load_error:
    print(json.dumps({'success': False, 'error': load_error}))
    sys.exit(0)
try:
    all_devices = select_key_devices(all_devices, post_data, devices_yaml)
except ValueError as exc:
    print(json.dumps({'success': False, 'error': str(exc)}))
    sys.exit(0)

# Ensure SSH key exists
ssh_key_path, key_generated, key_error = ensure_ssh_key(nfa_user)
if key_error:
    print(json.dumps({'success': False, 'error': f'SSH key error: {key_error}'}))
    sys.exit(0)

# Run setup for all devices in parallel. Key material is resolved; the
# ssh-key lock alone covers the fan-out.
release_configuration_lock()
results = []
tries = PasswordTries()
# In another order each time: two switches with a password of their own at the head of the list held up all the others, and again with
# the next click
random.shuffle(all_devices)
with ThreadPoolExecutor(max_workers=20) as executor:
    futures = {
        executor.submit(setup_device, device, password, ssh_key_path, nfa_user, tries): device
        for device in all_devices
    }
    for future in as_completed(futures):
        try:
            results.append(future.result())
        except Exception as e:
            device = futures[future]
            results.append({
                'hostname': device['hostname'],
                'ip': device['ip'],
                'username': device['username'],
                'send_key': 'fail',
                'sudo_fix': 'fail',
                'send_key_msg': str(e),
                'sudo_fix_msg': ''
            })

# Sort by hostname
results.sort(key=lambda r: r['hostname'])

# Summary
total = len(results)
send_key_ok = sum(1 for r in results if r['send_key'] in ('ok', 'already'))
sudo_fix_ok = sum(1 for r in results if r['sudo_fix'] == 'ok')
ready_ok = sum(1 for r in results
               if r['send_key'] in ('ok', 'already') and r['sudo_fix'] == 'ok')

print(json.dumps({
    'success': True,
    'key_generated': key_generated,
    'ssh_key': ssh_key_path,
    'total': total,
    'send_key_ok': send_key_ok,
    'sudo_fix_ok': sudo_fix_ok,
    'ready_ok': ready_ok,
    'all_ready': ready_ok == total,
    'results': results
}))
PYTHON
