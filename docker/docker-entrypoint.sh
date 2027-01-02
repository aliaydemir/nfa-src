#!/bin/bash
# NFA Docker Entrypoint
# Self-healing startup: ensures all required files/dirs exist with correct permissions
# Starts: nginx + fcgiwrap + cron

set -e

BACKUP_IMPORT_HELPER=/usr/local/libexec/nfa-backup-import.py
INSTALL_LIBRARY=/usr/local/libexec/nfa-install-library.sh
SETUP_SAFETY_HELPER=/usr/local/libexec/nfa-setup-safety.py

# ─── A release put in from inside the container ───
# Setup → Update NFA lays the files of a newer release out beside the running
# ones and has the container started again. They are put in place here, before
# anything of the release that is still in place runs; this script is then run
# again, as the one of the new release. A release whose first start does not
# get as far as the web server is taken out again here, at the start after it.
# docker/inplace-update.py is the program; the copy in the state directory is
# the one the release brought.
#
# This script, from its first line to the line "update hook ends", belongs to
# the image: taking a release out again depends on these lines being run by
# the release as well. One that has them differently is not put into a
# container of this image, and nfa/test_docker_app_layout.py counts a change
# here as a change to the image.
NFA_INPLACE_DIR="${NFA_INPLACE_DIR:-/var/lib/nfa-inplace}"
# A rollback copy exists before the first live file changes. Its presence
# requires a usable recovery program, even if the state file was lost.
if [ -z "${NFA_INPLACE_BOOTED:-}" ] && [ -z "${NFA_VRF_REEXEC:-}" ] \
        && { [ -e "$NFA_INPLACE_DIR/previous/complete" ] \
            || grep -qs '"state"[[:space:]]*:[[:space:]]*"applying"' "$NFA_INPLACE_DIR/state.json"; } \
        && { [ ! -f "$NFA_INPLACE_DIR/tool.py" ] || [ ! -f "$NFA_INPLACE_DIR/state.json" ]; }; then
    echo "ERROR: incomplete update recovery files; keeping the rollback copy" >&2
    exit 1
fi
if [ -z "${NFA_INPLACE_BOOTED:-}" ] && [ -z "${NFA_VRF_REEXEC:-}" ] \
        && [ -f "$NFA_INPLACE_DIR/tool.py" ] && [ -f "$NFA_INPLACE_DIR/state.json" ]; then
    inplace_rc=0
    python3 "$NFA_INPLACE_DIR/tool.py" boot --state-dir "$NFA_INPLACE_DIR" || inplace_rc=$?
    export NFA_INPLACE_BOOTED=1
    if [ "$inplace_rc" -eq 10 ]; then
        exec /bin/bash "$0" "$@"
    elif [ "$inplace_rc" -ne 0 ] && { [ -e "$NFA_INPLACE_DIR/previous/complete" ] \
            || grep -qs '"state"[[:space:]]*:[[:space:]]*"applying"' "$NFA_INPLACE_DIR/state.json"; }; then
        # The program was ended while it replaced files. Nothing is started
        # on half of a release: the next start goes on where this one stopped.
        echo "ERROR: putting the release in place was cut short; this start ends so that the next one finishes it" >&2
        exit 1
    fi
fi
# ─── update hook ends ───

# The entrypoint re-runs itself once inside the management VRF (see below);
# print the banner only on the first pass.
if [ -z "${NFA_VRF_REEXEC:-}" ]; then
    echo "╔══════════════════════════════════════╗"
    echo "║      NFA Network Monitoring          ║"
    printf '║      %-32s║\n' "Docker Container v$(cat /var/www/html/VERSION 2>/dev/null || echo '?')"
    echo "╚══════════════════════════════════════╝"
fi

# ─── Time zone ───
# cron starts its jobs without the variables of the container: they read
# /etc/localtime. So TZ goes there, and what the host mounted there into TZ.
_zone=${TZ:-UTC}
_zone=${_zone#:}
if grep -qs ' /etc/localtime ' /proc/self/mountinfo; then
    export TZ=:/etc/localtime
elif [ "$_zone" = UTC ] || [ "$_zone" = /etc/localtime ]; then
    :       # as in the image
elif [[ "$_zone" =~ ^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+)*$ ]] && [ -f "/usr/share/zoneinfo/$_zone" ]; then
    ln -sfn "/usr/share/zoneinfo/$_zone" /etc/localtime && printf '%s\n' "$_zone" > /etc/timezone || true
    export TZ="$_zone"
else
    # An image from before NFA 0.1.87 that was updated from inside has no such files
    echo "⚠ TZ=$TZ is no time zone that this image knows, such as Europe/Istanbul; all times are in UTC" >&2
    export TZ=UTC
fi

# ─── VRF Setup (Cumulus switch only) ───
# With --network host on a Cumulus switch the container shares the switch's
# network namespace but starts in the default VRF, while the devices NFA has
# to reach are behind the management VRF. Re-run this entrypoint inside that
# VRF so every service started below (cron, fcgiwrap, sshd, console-pty, nginx)
# opens its sockets there.
#
# Nothing is added to the switch's routing policy; the only change made there
# is removing the rule described next. Earlier images added an unscoped
# "pref 100 lookup <mgmt table>" rule instead. It sat ahead of the l3mdev and
# local rules, so the switch resolved its own in-band IPv4 addresses through
# the mgmt table and stopped answering ARP and ping on them.
#
# NFA_ENTER_MGMT_VRF=no keeps the services in the default VRF (for a host
# whose devices or clients are reached in-band); the old rule is still removed.
NFA_MGMT_VRF=mgmt
# The VRF the services run in, when they run in one. Read by nfa-vrf.
NFA_SERVICE_VRF_FILE="${NFA_SERVICE_VRF_FILE:-/run/nfa-service-vrf}"
# Where the kernel publishes each network device's ifindex.
NFA_SYS_CLASS_NET="${NFA_SYS_CLASS_NET:-/sys/class/net}"
# ifindex of the VRF device the services were started in; empty when they run
# in the default VRF. The services' sockets stay bound to that one device, so
# the watchdog at the end of this file reports when the VRF is replaced.
MGMT_VRF_IFINDEX=""
# One-line outcome, repeated next to the ready message at the end of start-up.
MGMT_VRF_STATUS=""
# Set while the rule of an earlier image is still on the host; repeated there
# too. The first pass hands it to the re-run through the environment.
MGMT_RULE_WARNING="${NFA_MGMT_RULE_WARNING:-}"
unset NFA_MGMT_RULE_WARNING

# Run inside the VRF before committing to it: a listener on 127.0.0.1 must be
# reachable from a second socket in the same VRF. The services depend on
# exactly this (nginx to console-pty, the readiness probes below), and it does
# not hold where VRF-local loopback traffic is filtered or the local rule is
# consulted ahead of the l3mdev rule.
MGMT_VRF_LOOPBACK_PROBE='
import socket
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen(1)
client = socket.socket()
client.settimeout(3)
client.connect(server.getsockname())
'

_mgmt_vrf_table() {
    # `ip vrf show NAME` prints "NAME TABLE" and fails when the VRF is absent.
    ip vrf show "$1" 2>/dev/null |
        awk -v vrf="$1" '$1 == vrf && $2 ~ /^[0-9]+$/ { print $2; exit }'
}

# Remove the rule an earlier image left on the host. It is recognised by its
# exact shape: IPv4, pref 100, "from all", lookup <mgmt table>, nothing else.
# A delete request ignores every selector it does not name, so the rule is only
# removed when no other pref-100 rule points at the same table.
_remove_legacy_mgmt_rule() {
    local vrf="$1" table="$2" counts legacy other
    counts=$(ip -4 rule show 2>/dev/null | awk -v vrf="$vrf" -v table="$table" '
        $1 == "100:" {
            target = ""
            for (i = 2; i < NF; i++) if ($i == "lookup") target = $(i + 1)
            if (target != vrf && target != table) next
            if (NF == 5 && $2 == "from" && $3 == "all" && $4 == "lookup") legacy++
            else other++
        }
        END { printf "%d %d\n", legacy, other }')
    legacy=${counts%% *}
    other=${counts##* }
    case "$legacy$other" in ''|*[!0-9]*) return 0 ;; esac
    [ "$legacy" -gt 0 ] || return 0
    # Each warning is one line, so a grep of the log shows all of it.
    if [ "$other" -ne 0 ]; then
        MGMT_RULE_WARNING="⚠ an earlier NFA image left an unscoped $vrf VRF rule (pref 100) on this host; it was not removed because other pref-100 rules use the same table. Review on the host: ip -4 rule show"
        echo "$MGMT_RULE_WARNING" >&2
        return 0
    fi
    while [ "$legacy" -gt 0 ]; do
        if ! ip -4 rule del pref 100 table "$table" 2>/dev/null; then
            MGMT_RULE_WARNING="⚠ an earlier NFA image left an unscoped $vrf VRF rule (pref 100) on this host and it could not be removed. Run on the host: sudo ip rule del pref 100 table $table"
            echo "$MGMT_RULE_WARNING" >&2
            return 0
        fi
        legacy=$((legacy - 1))
    done
    echo "✓ removed the unscoped $vrf VRF rule (pref 100) left by an earlier NFA image"
}

# $1 VRF, $2 why it was not entered, $3 what the failed command printed
_mgmt_vrf_not_entered() {
    MGMT_VRF_STATUS="⚠ $1 VRF not entered: $2${3:+ [reported: $3]}; services run in the default VRF and may not reach the management network"
    echo "$MGMT_VRF_STATUS" >&2
}

_enter_mgmt_vrf() {
    local vrf="$NFA_MGMT_VRF" table enter probe_error reason
    # A restarted container keeps its writable layer: never trust an old marker.
    # Only a file the entrypoint could have written is removed.
    if [ -f "$NFA_SERVICE_VRF_FILE" ] || [ -L "$NFA_SERVICE_VRF_FILE" ]; then
        rm -f -- "$NFA_SERVICE_VRF_FILE" 2>/dev/null || true
    fi
    table=$(_mgmt_vrf_table "$vrf")
    [ -n "$table" ] || return 0
    if [ "$(ip vrf identify 2>/dev/null)" = "$vrf" ]; then
        [ -e "$NFA_SERVICE_VRF_FILE" ] ||
            printf '%s\n' "$vrf" > "$NFA_SERVICE_VRF_FILE" 2>/dev/null || true
        MGMT_VRF_IFINDEX=$(cat "$NFA_SYS_CLASS_NET/$vrf/ifindex" 2>/dev/null) || MGMT_VRF_IFINDEX=""
        case "$MGMT_VRF_IFINDEX" in *[!0-9]*) MGMT_VRF_IFINDEX="" ;; esac
        MGMT_VRF_STATUS="✓ $vrf VRF detected (table $table) — services run inside it"
        echo "$MGMT_VRF_STATUS"
        return 0
    fi
    _remove_legacy_mgmt_rule "$vrf" "$table"
    enter=$(printf '%s' "${NFA_ENTER_MGMT_VRF:-yes}" | tr '[:upper:]' '[:lower:]')
    case "$enter" in
        no|false|off|0)
            MGMT_VRF_STATUS="✓ $vrf VRF detected (table $table) — NFA_ENTER_MGMT_VRF=$NFA_ENTER_MGMT_VRF, services stay in the default VRF"
            echo "$MGMT_VRF_STATUS"
            return 0
            ;;
        yes|true|on|1) ;;
        *)
            echo "⚠ NFA_ENTER_MGMT_VRF=$NFA_ENTER_MGMT_VRF is not understood (use yes or no); entering the $vrf VRF" >&2
            ;;
    esac
    if [ -n "${NFA_VRF_REEXEC:-}" ]; then
        _mgmt_vrf_not_entered "$vrf" "the entrypoint is still outside it after re-running"
        return 0
    fi
    # Sockets bound to a VRF use the VRF device as their loopback, so the
    # services' own 127.0.0.1 listeners need that address on it.
    if ! ip -4 -o addr show dev "$vrf" 2>/dev/null | grep -q ' 127\.0\.0\.1/'; then
        _mgmt_vrf_not_entered "$vrf" "it has no 127.0.0.1 address"
        return 0
    fi
    # `ip vrf exec` creates a cgroup and attaches a BPF program to it.
    if ! probe_error=$(ip vrf exec "$vrf" true 2>&1); then
        _mgmt_vrf_not_entered "$vrf" \
            "'ip vrf exec' is not usable here (the container needs --privileged)" \
            "${probe_error##*$'\n'}"
        return 0
    fi
    if ! probe_error=$(ip vrf exec "$vrf" python3 -c "$MGMT_VRF_LOOPBACK_PROBE" 2>&1); then
        # Keep the last line: for a Python traceback that is the exception.
        probe_error=${probe_error##*$'\n'}
        case "$probe_error" in
            *TimeoutError*|*"timed out"*)
                reason="a 127.0.0.1 connection inside it timed out (does the host firewall drop loopback traffic on the $vrf device?)" ;;
            *ConnectionRefused*)
                reason="a 127.0.0.1 connection inside it was refused (is the local rule ahead of the l3mdev rule in 'ip rule show'?)" ;;
            *)
                reason="127.0.0.1 is not usable inside it" ;;
        esac
        _mgmt_vrf_not_entered "$vrf" "$reason" "$probe_error"
        return 0
    fi
    [ -z "$MGMT_RULE_WARNING" ] || export NFA_MGMT_RULE_WARNING="$MGMT_RULE_WARNING"
    export NFA_VRF_REEXEC=1
    exec ip vrf exec "$vrf" /bin/bash "$0" "$@"
}
_enter_mgmt_vrf "$@"

# ─── SSH Key Setup ───
# Support mounting host SSH keys as read-only volume
mkdir -p /home/nfa/.ssh
if [ -d /home/nfa/.ssh-mount ]; then
    # Copy mounted keys (read-only mount → writable .ssh)
    cp -n /home/nfa/.ssh-mount/id_* /home/nfa/.ssh/ 2>/dev/null || true
    cp -n /home/nfa/.ssh-mount/known_hosts /home/nfa/.ssh/ 2>/dev/null || true
fi
# Named-volume imports performed through `docker cp` commonly arrive owned by
# root. Normalize every startup, not only the legacy read-only mount path.
chown -R nfa:nfa /home/nfa/.ssh/
chmod 700 /home/nfa/.ssh
chmod 600 /home/nfa/.ssh/id_* 2>/dev/null || true
chmod 644 /home/nfa/.ssh/known_hosts 2>/dev/null || true

# The default named volume and `docker cp` imports can both arrive root-owned.
# The web workflows need group access to inventory/playbooks while Ansible runs
# as the nfa service user.
mkdir -p /home/nfa/ansible
chown -R nfa:www-data /home/nfa/ansible
chmod 775 /home/nfa/ansible

if [ -f /home/nfa/.ssh/id_rsa ] || [ -f /home/nfa/.ssh/id_ed25519 ]; then
    echo "✓ SSH keys found"
else
    echo "⚠ No SSH keys — use SSH Setup from web UI, or mount keys:"
    echo "  docker run ... -v ~/.ssh:/home/nfa/.ssh-mount:ro ..."
fi

# ─── Persistent system configuration ───
# Keep mutable /etc configuration in one data directory. docker-compose mounts
# this directory as a named volume; legacy direct file bind mounts are detected
# and left untouched. A plain `docker run` remains backward compatible, with
# persistence for the lifetime of that container's writable layer.
if ! command -v mountpoint >/dev/null 2>&1; then
    echo "ERROR: mountpoint (util-linux) is required for safe volume migration; rebuild the image" >&2
    exit 1
fi
SYSTEM_CONFIG_DIR="${NFA_SYSTEM_CONFIG_DIR:-/home/nfa/nfa/system-config}"
mkdir -p "$SYSTEM_CONFIG_DIR" /etc/dhcp /etc/default
chown nfa:www-data "$SYSTEM_CONFIG_DIR" 2>/dev/null || true
chmod 2770 "$SYSTEM_CONFIG_DIR" 2>/dev/null || true

_is_direct_mount() {
    command -v mountpoint >/dev/null 2>&1 && mountpoint -q "$1" 2>/dev/null
}

_persist_system_file() {
    local name="$1" app_path="$2" owner="$3" mode="$4"
    local persistent="$SYSTEM_CONFIG_DIR/$name" resolved=""

    if _is_direct_mount "$app_path"; then
        echo "  ✓ Legacy direct mount retained: $app_path"
        return 0
    fi
    if [ ! -e "$persistent" ]; then
        if [ -e "$app_path" ] || [ -L "$app_path" ]; then
            resolved=$(readlink -f "$app_path" 2>/dev/null || true)
            if [ -n "$resolved" ] && [ -e "$resolved" ]; then
                cp -a "$resolved" "$persistent"
            else
                touch "$persistent"
            fi
        else
            touch "$persistent"
        fi
    fi
    rm -f "$app_path"
    ln -s "$persistent" "$app_path"
    chown "$owner" "$persistent" 2>/dev/null || true
    chmod "$mode" "$persistent" 2>/dev/null || true
}

# Keep shared transaction locks on stable, regular inodes. Opening with
# O_NOFOLLOW and applying ownership/mode through the descriptor prevents a
# stale or hostile symlink from redirecting startup's root operations.
_prepare_shared_lock_files() {
    python3 - "$@" <<'PYTHON'
import grp
import os
import stat
import sys

group_id = grp.getgrnam("www-data").gr_gid
base_flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
base_flags |= getattr(os, "O_NOFOLLOW", 0)

for path in sys.argv[1:]:
    if not os.path.isabs(path):
        raise SystemExit(f"transaction lock path must be absolute: {path}")
    try:
        descriptor = os.open(path, base_flags | os.O_CREAT | os.O_EXCL, 0o660)
    except FileExistsError:
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode):
            raise SystemExit(f"transaction lock is not a regular file: {path}")
        descriptor = os.open(path, base_flags)
        opened = os.fstat(descriptor)
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            os.close(descriptor)
            raise SystemExit(f"transaction lock changed while opening: {path}")
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode):
            raise SystemExit(f"transaction lock is not a regular file: {path}")
        os.fchown(descriptor, 0, group_id)
        os.fchmod(descriptor, 0o660)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
PYTHON
}

# Prepare config-write recovery authority early.  Recovery runs after the core
# runtime identity is loaded, but before application-config seeding/consumers.
# Normalize this mounted state once; later broad permission repair skips it.
PROVISION_STATE_DIR="${NFA_PROVISION_STATE_DIR:-/var/lib/nfa/provision-state}"
while [ "$PROVISION_STATE_DIR" != "/" ] && \
      [ "${PROVISION_STATE_DIR%/}" != "$PROVISION_STATE_DIR" ]; do
    PROVISION_STATE_DIR="${PROVISION_STATE_DIR%/}"
done
case "$PROVISION_STATE_DIR" in
    /*) ;;
    *)
        echo "ERROR: persistent Provision state path must be absolute" >&2
        exit 1
        ;;
esac
if [ "$PROVISION_STATE_DIR" = "/" ] || [ "$PROVISION_STATE_DIR" = "/var/lib/nfa" ]; then
    echo "ERROR: persistent Provision state path is too broad: $PROVISION_STATE_DIR" >&2
    exit 1
fi
export NFA_PROVISION_STATE_DIR="$PROVISION_STATE_DIR"
if [ -L "$PROVISION_STATE_DIR" ] || \
   { [ -e "$PROVISION_STATE_DIR" ] && [ ! -d "$PROVISION_STATE_DIR" ]; }; then
    echo "ERROR: unsafe persistent Provision state path: $PROVISION_STATE_DIR" >&2
    exit 1
fi
mkdir -p "$PROVISION_STATE_DIR"
chown nfa:www-data "$PROVISION_STATE_DIR" 2>/dev/null || true
chmod 2770 "$PROVISION_STATE_DIR" 2>/dev/null || true

CONFIG_WRITE_JOURNAL_DIR="$PROVISION_STATE_DIR/config-write-journals"
export NFA_DIRECT_WRITE_STATE_DIR="$CONFIG_WRITE_JOURNAL_DIR"
if [ -L "$CONFIG_WRITE_JOURNAL_DIR" ] || \
   { [ -e "$CONFIG_WRITE_JOURNAL_DIR" ] && [ ! -d "$CONFIG_WRITE_JOURNAL_DIR" ]; }; then
    echo "ERROR: unsafe persistent config-write journal path: $CONFIG_WRITE_JOURNAL_DIR" >&2
    exit 1
fi
mkdir -p "$CONFIG_WRITE_JOURNAL_DIR"
chown nfa:www-data "$CONFIG_WRITE_JOURNAL_DIR"
# GNU chmod preserves setgid on directories unless the numeric mode has an
# extra leading zero. This child is created under a 2770 parent, so use 00700
# to clear the inherited bit on a fresh Docker volume/writable layer.
chmod 00700 "$CONFIG_WRITE_JOURNAL_DIR"
if [ "$(stat -c '%U:%G:%a' -- "$CONFIG_WRITE_JOURNAL_DIR" 2>/dev/null || true)" != \
     "nfa:www-data:700" ]; then
    echo "ERROR: could not secure persistent config-write journal directory" >&2
    exit 1
fi

_persist_system_file nfa.conf /etc/nfa.conf nfa:www-data 660
_persist_system_file dhcpd.conf /etc/dhcp/dhcpd.conf nfa:www-data 664
_persist_system_file dhcpd.hosts /etc/dhcp/dhcpd.hosts nfa:www-data 664
_persist_system_file isc-dhcp-server /etc/default/isc-dhcp-server nfa:www-data 664
_prepare_shared_lock_files /etc/nfa.conf.lock /etc/nfa-users.conf.lock

# A killed Setup restore may have left /etc/nfa.conf only partly activated.
# Recover from the persistent, hashed authority before asking nfa-config to
# parse that file. Arguments are fixed image paths; no config data is trusted.
if [ -L "$BACKUP_IMPORT_HELPER" ] || [ ! -f "$BACKUP_IMPORT_HELPER" ] || \
   [ "$(stat -c '%u:%g:%a' -- "$BACKUP_IMPORT_HELPER" 2>/dev/null || true)" != "0:0:755" ]; then
    echo "ERROR: root-owned backup/import helper is missing or unsafe; rebuild the image" >&2
    exit 1
fi
if ! python3 "$BACKUP_IMPORT_HELPER" recover \
    --nfa-dir /home/nfa/nfa \
    --user nfa \
    --web-root /var/www/html; then
    echo "ERROR: retained NFA backup import could not be recovered; startup stopped" >&2
    exit 1
fi

if [ ! -x /usr/local/bin/nfa-config ]; then
    echo "ERROR: required /usr/local/bin/nfa-config helper is missing; rebuild the image" >&2
    exit 1
fi
if ! /usr/local/bin/nfa-config --require-config \
    --require-key NFA_DIR --require-key NFA_USER --require-key WEB_ROOT \
    >/dev/null 2>&1; then
    echo "ERROR: persistent /etc/nfa.conf is missing or lacks core runtime settings" >&2
    exit 1
fi
NFA_CONF_REAL=$(readlink -f /etc/nfa.conf 2>/dev/null || echo /etc/nfa.conf)

_set_nfa_conf_value() {
    local key="$1" value="$2" only_if_missing="${3:-false}" direct_mount=false
    if _is_direct_mount /etc/nfa.conf; then
        direct_mount=true
    fi
    # Never truncate a live single-file bind mount.  Docker rejects replacing
    # that mountpoint with rename(2), and an in-place rewrite has no crash-safe
    # rollback boundary.  Normal system-config targets are updated under the
    # shared lock with a same-directory, durably staged atomic replacement.
    python3 - "$NFA_CONF_REAL" "$key" "$value" "$direct_mount" \
        "$only_if_missing" /etc/nfa.conf.lock <<'PYTHON_SET_NFA_CONF'
import fcntl
import os
import pathlib
import stat
import tempfile
import sys

path = pathlib.Path(sys.argv[1])
key = sys.argv[2]
value = sys.argv[3]
direct_mount = sys.argv[4] == "true"
only_if_missing = sys.argv[5] == "true"
lock_path = pathlib.Path(sys.argv[6])
if any(character in value for character in ("\x00", "\n", "\r")):
    raise SystemExit(f"invalid control character in {key}")

lock_flags = os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
lock_flags |= getattr(os, "O_NOFOLLOW", 0)
lock_descriptor = os.open(lock_path, lock_flags)
temporary = None
try:
    lock_metadata = os.fstat(lock_descriptor)
    if not stat.S_ISREG(lock_metadata.st_mode):
        raise SystemExit("NFA configuration lock is not a regular file")
    fcntl.flock(lock_descriptor, fcntl.LOCK_EX)

    original = path.read_text(encoding="utf-8")
    lines = original.splitlines(keepends=True)
    replacement = f"{key}={value}\n"
    output = []
    replaced = False
    for line in lines:
        if line.startswith(f"{key}="):
            if only_if_missing:
                output.append(line)
            elif not replaced:
                output.append(replacement)
            replaced = True
            continue
        output.append(line)
    if not replaced:
        if output and not output[-1].endswith("\n"):
            output[-1] += "\n"
        output.append(replacement)
    content = "".join(output)

    if content == original:
        raise SystemExit(0)
    if direct_mount:
        raise SystemExit(
            f"ERROR: {path} is a legacy single-file Docker mount and {key} "
            "requires a change. The live file was not modified. Remove that "
            "file mount and use the nfa-system-config directory/named volume "
            "at /home/nfa/nfa/system-config, then restart."
        )

    metadata = path.stat()
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, metadata.st_mode & 0o7777)
        os.chown(temporary, metadata.st_uid, metadata.st_gid)
        os.replace(temporary, path)
        temporary = None
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        directory_descriptor = os.open(path.parent, directory_flags)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
        if path.read_text(encoding="utf-8") != content:
            raise SystemExit("NFA configuration readback mismatch")
    except Exception:
        raise
finally:
    if temporary is not None:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    os.close(lock_descriptor)
PYTHON_SET_NFA_CONF
}

_read_isc_dhcp_interface() {
    # INTERFACESv4 is authoritative; the bare INTERFACES fallback keeps files
    # written before that fix readable until their next save.
    local file=/etc/default/isc-dhcp-server key value
    [ -f "$file" ] || return 0
    for key in INTERFACESv4 INTERFACES; do
        value=$(sed -n "s/^[[:space:]]*${key}[[:space:]]*=[[:space:]]*\"\([^\"]*\)\".*/\1/p" \
            "$file" | head -n 1)
        value=${value%% *}
        if [ -n "$value" ]; then
            printf '%s\n' "$value"
            return 0
        fi
    done
}

_set_isc_dhcp_interfaces() {
    local interface="$1" direct_mount=false target
    target=$(readlink -f /etc/default/isc-dhcp-server 2>/dev/null || \
        echo /etc/default/isc-dhcp-server)
    if _is_direct_mount /etc/default/isc-dhcp-server; then
        direct_mount=true
    fi
    python3 - "$target" "$interface" "$direct_mount" <<'PYTHON_SET_ISC_DHCP_DEFAULT'
import os
import pathlib
import stat
import sys
import tempfile

path = pathlib.Path(sys.argv[1])
interface = sys.argv[2]
direct_mount = sys.argv[3] == "true"
if not interface or any(character in interface for character in ('\x00', '\n', '\r', '"')):
    raise SystemExit("invalid DHCP interface value")
desired = f'INTERFACESv4="{interface}"\nINTERFACESv6=""\n'.encode("utf-8")
current = path.read_bytes()
if current == desired:
    raise SystemExit(0)
if direct_mount:
    raise SystemExit(
        "ERROR: /etc/default/isc-dhcp-server is a legacy single-file Docker "
        "mount and requires a change. The live file was not modified. Remove "
        "that file mount and use the nfa-system-config directory/named volume "
        "at /home/nfa/nfa/system-config, then restart."
    )

metadata = path.stat()
if not stat.S_ISREG(metadata.st_mode):
    raise SystemExit("ISC DHCP defaults target is not a regular file")
descriptor, temporary = tempfile.mkstemp(
    prefix=f".{path.name}.", dir=path.parent
)
try:
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(desired)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, stat.S_IMODE(metadata.st_mode))
    os.chown(temporary, metadata.st_uid, metadata.st_gid)
    os.replace(temporary, path)
    temporary = None
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    directory_descriptor = os.open(path.parent, directory_flags)
    try:
        os.fsync(directory_descriptor)
    finally:
        os.close(directory_descriptor)
    if path.read_bytes() != desired:
        raise SystemExit("ISC DHCP defaults readback mismatch")
finally:
    if temporary is not None:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
PYTHON_SET_ISC_DHCP_DEFAULT
}

# ─── Ansible Directory Setup ───
if [ -n "$ANSIBLE_DIR" ] && [ "$ANSIBLE_DIR" != "NoNe" ] && [ -d "$ANSIBLE_DIR" ]; then
    _set_nfa_conf_value ANSIBLE_DIR "$ANSIBLE_DIR"
    chown -R nfa:www-data "$ANSIBLE_DIR" 2>/dev/null || true
    echo "  ✓ Ansible directory: $ANSIBLE_DIR"
fi

# ─── Editor Root Setup ───
if [ -n "$EDITOR_ROOT" ] && [ -d "$EDITOR_ROOT" ]; then
    _set_nfa_conf_value EDITOR_ROOT "$EDITOR_ROOT"
fi
echo "  ✓ Fabric Editor: $(grep '^EDITOR_ROOT=' /etc/nfa.conf | cut -d= -f2)"

# ─── Shared config permissions ───
usermod -aG nfa www-data 2>/dev/null || true
usermod -aG www-data nfa 2>/dev/null || true
chown nfa:www-data /etc/nfa.conf
chmod 660 /etc/nfa.conf
_prepare_shared_lock_files /etc/nfa.conf.lock /etc/nfa-users.conf.lock

# Resolve any killed legacy direct-file editor transaction before config
# seeding, devices parsing, upgrade reconciliation, or cron startup.  The
# helper owns a fixed target allowlist and takes global -> inventory -> file
# locks; an unknown/corrupt retained authority stops startup.
# The pages run as root here and the Provision scheduler as www-data: whichever
# came first owned these locks, and after a page the scheduler could not open them.
_prepare_shared_lock_files /var/www/html/.inventory.lock \
    /var/www/html/.dhcp-operation.lock /var/www/html/.dhcp-validate.lock
if [ -L "$SETUP_SAFETY_HELPER" ] || [ ! -f "$SETUP_SAFETY_HELPER" ] || \
   [ "$(stat -c '%u:%g:%a' -- "$SETUP_SAFETY_HELPER" 2>/dev/null || true)" != "0:0:755" ]; then
    echo "ERROR: root-owned setup recovery helper is missing or unsafe; rebuild the image" >&2
    exit 1
fi
if ! CONFIG_WRITE_RECOVERY=$(sudo -n -H -u nfa /usr/bin/python3 \
    "$SETUP_SAFETY_HELPER" recover-all \
    --nfa-dir /home/nfa/nfa \
    --web-root /var/www/html \
    --inventory-lock /var/www/html/.inventory.lock \
    --direct-write-state-dir "$CONFIG_WRITE_JOURNAL_DIR" 2>&1); then
    echo "ERROR: retained config-write journal could not be recovered; startup stopped" >&2
    echo "$CONFIG_WRITE_RECOVERY" >&2
    exit 1
fi
echo "✓ Persistent config-write recovery checked"

# ─── Single config directory (optional, backward compatible) ───
# Manage ALL user config from ONE mounted dir (like monitor-results):
#   -v /host/configs:/home/nfa/nfa/config
# When mounted: missing files self-seed from baked-in defaults, then the
# app-expected paths are symlinked into the dir so edits persist to the host.
# When NOT mounted: legacy individual-file mounts / baked-in files keep working.
CONFIG_DIR=/home/nfa/nfa/config
mkdir -p "$CONFIG_DIR"
chown nfa:www-data "$CONFIG_DIR" 2>/dev/null || true
chmod 775 "$CONFIG_DIR" 2>/dev/null || true
if [ ! -f /var/www/html/serial-mapping.txt ]; then
    printf '# Serial → Hostname mapping for ZTP config resolution\n# Format: SERIAL_NUMBER  HOSTNAME\n\n' \
        > /var/www/html/serial-mapping.txt
fi
if [ ! -f /var/www/html/display-aliases.json ]; then
    printf '{"interfaces":{},"devices":{}}\n' > /var/www/html/display-aliases.json
fi

if command -v mountpoint >/dev/null 2>&1 && mountpoint -q "$CONFIG_DIR" 2>/dev/null; then
    _setup_config_file() {
        local name="$1" app_path="$2" owner="$3" mode="$4"
        local src="$CONFIG_DIR/$name"
        # Seed config dir from baked-in/default file on first run
        if [ ! -f "$src" ] && [ -f "$app_path" ]; then
            cp -a "$(readlink -f "$app_path")" "$src" 2>/dev/null || cp "$app_path" "$src" 2>/dev/null || true
        fi
        # Point the app-expected path at the file in the config dir
        if [ -f "$src" ]; then
            rm -f "$app_path" 2>/dev/null || true
            ln -sf "$src" "$app_path" 2>/dev/null || true
            chown "$owner" "$src" 2>/dev/null || true
            chmod "$mode" "$src" 2>/dev/null || true
        fi
    }
    _setup_config_file devices.yaml         /home/nfa/nfa/devices.yaml      nfa:www-data    664
    _setup_config_file tracking.yaml        /home/nfa/nfa/tracking.yaml     nfa:www-data    664
    _setup_config_file bmc.yaml             /home/nfa/nfa/bmc.yaml          nfa:www-data    664
    _setup_config_file topology.dot         /var/www/html/topology.dot          nfa:www-data    664
    _setup_config_file topology_config.yaml /var/www/html/topology_config.yaml  nfa:www-data    664
    _setup_config_file nfa-users.conf     /etc/nfa-users.conf               www-data:www-data 600
    _setup_config_file notifications.yaml   /home/nfa/nfa/notifications.yaml nfa:www-data   664
    _setup_config_file inventory.json       /var/www/html/inventory.json        nfa:www-data    664
    _setup_config_file cumulus-ztp.sh       /var/www/html/cumulus-ztp.sh        nfa:www-data    775
    _setup_config_file serial-mapping.txt   /var/www/html/serial-mapping.txt    nfa:www-data    664
    _setup_config_file display-aliases.json /var/www/html/display-aliases.json  nfa:www-data    664
    # Scripts read topology files from the nfa dir → keep those symlinks valid
    ln -sf /var/www/html/topology.dot /home/nfa/nfa/topology.dot 2>/dev/null || true
    ln -sf /var/www/html/topology_config.yaml /home/nfa/nfa/topology_config.yaml 2>/dev/null || true
    echo "✓ Persistent application configuration directory active: $CONFIG_DIR"
fi

# A mounted config directory keeps notifications.yaml across image upgrades, so
# a default introduced or changed in a newer image would never reach it. Run
# after the symlink is in place: the helper writes through the link and only
# moves keys the operator has never touched.
if [ -x /usr/local/libexec/nfa-config-provenance.py ] && \
   [ -f /usr/local/libexec/nfa-notifications-shipped.yaml ] && \
   [ -f /home/nfa/nfa/notifications.yaml ]; then
    python3 /usr/local/libexec/nfa-config-provenance.py merge \
        --target /home/nfa/nfa/notifications.yaml \
        --shipped /usr/local/libexec/nfa-notifications-shipped.yaml \
        --lock /etc/nfa.conf.lock || true
    echo "✓ Notification defaults reconciled"
fi

# Normalize the baked-in, legacy-bind, and single-config-volume layouts alike.
# chown/chmod follow the managed symlink when CONFIG_DIR is mounted.
chown nfa:www-data /var/www/html/display-aliases.json 2>/dev/null || true
chmod 664 /var/www/html/display-aliases.json 2>/dev/null || true

# monitor-results is a persistent volume in both Compose modes. If a container
# is recreated before the next collection, restore the last fully published
# Assets input so direct analyzer/AI consumers retain the same last-known-good
# inventory as the authenticated Assets API.
PIPELINE_ASSETS_SNAPSHOT=/home/nfa/nfa/monitor-results/.pipeline-inputs/assets.ini
if [ ! -s /home/nfa/nfa/assets.ini ] && [ -s "$PIPELINE_ASSETS_SNAPSHOT" ]; then
    cp -p "$PIPELINE_ASSETS_SNAPSHOT" /home/nfa/nfa/assets.ini
    chown nfa:www-data /home/nfa/nfa/assets.ini
    chmod 664 /home/nfa/nfa/assets.ini
    echo "✓ Restored last-known-good Assets snapshot from persistent monitor data"
fi

# ─── devices.yaml Setup ───
if [ -f /home/nfa/nfa/devices.yaml ]; then
    chown nfa:www-data /home/nfa/nfa/devices.yaml
    chmod 664 /home/nfa/nfa/devices.yaml
    # grep -c prints the 0 itself when nothing matches.
    echo "✓ devices.yaml loaded ($(grep -c '^\s*[0-9]' /home/nfa/nfa/devices.yaml 2>/dev/null || true) devices)"
    # The image ships an empty inventory; nothing is collected until it has devices.
    if grep -qx 'devices: {}' /home/nfa/nfa/devices.yaml 2>/dev/null; then
        echo "  No devices defined yet — add them under Assets → Edit Devices (sample: /home/nfa/nfa/devices.yaml.example)"
    fi
else
    echo "⚠ No devices.yaml found"
    echo "  Mount with: -v /path/to/devices.yaml:/home/nfa/nfa/devices.yaml"
fi

# ─── Switch lifecycle tracking ───
if [ ! -f /home/nfa/nfa/tracking.yaml ]; then
    printf 'version: 1\ndefault_state: commissioning\nswitches: {}\n' \
        > /home/nfa/nfa/tracking.yaml
fi
chown nfa:www-data /home/nfa/nfa/tracking.yaml
chmod 664 /home/nfa/nfa/tracking.yaml

# Expected BMC cabling is operator configuration, never scan-generated data.
if [ ! -f /home/nfa/nfa/bmc.yaml ]; then
    printf 'version: 1\nmappings: []\n' > /home/nfa/nfa/bmc.yaml
fi
chown nfa:www-data /home/nfa/nfa/bmc.yaml
chmod 664 /home/nfa/nfa/bmc.yaml

# ─── Topology files Setup ───
# Real files in web root (editable from web UI), symlinks in nfa dir (used by scripts)
for f in topology.dot topology_config.yaml; do
    # If file exists in web root (baked in or volume-mounted), ensure symlink
    if [ -f "/var/www/html/$f" ] && [ ! -L "/home/nfa/nfa/$f" ]; then
        rm -f "/home/nfa/nfa/$f"
        ln -sf "/var/www/html/$f" "/home/nfa/nfa/$f"
    fi
    # If file only exists in nfa dir (not a symlink), move to web root
    if [ -f "/home/nfa/nfa/$f" ] && [ ! -L "/home/nfa/nfa/$f" ] && [ ! -f "/var/www/html/$f" ]; then
        mv "/home/nfa/nfa/$f" "/var/www/html/$f"
        ln -sf "/var/www/html/$f" "/home/nfa/nfa/$f"
    fi
    if [ -f "/var/www/html/$f" ]; then
        chown nfa:www-data "/var/www/html/$f"
        chmod 664 "/var/www/html/$f"
    fi
done
echo "✓ Topology files ready"

# ─── Persistent data directories ───
MONITOR_SOURCE_DIR=/home/nfa/nfa/monitor-results
MONITOR_WEB_DIR=/var/www/html/monitor-results
MONITOR_WEB_PARENT=$(dirname "$MONITOR_WEB_DIR")
MONITOR_SEED_BACKUP="$MONITOR_WEB_PARENT/.monitor-results.seed-backup"

_remove_monitor_seed_path() {
    local path="$1"
    if [ -L "$path" ] || [ -f "$path" ]; then
        rm -f -- "$path"
    elif [ -d "$path" ]; then
        rm -rf -- "$path"
    fi
}

_seed_monitor_web_tree() {
    local source="$1" target="$2" stage
    stage=$(mktemp -d "$MONITOR_WEB_PARENT/.monitor-results.seed.XXXXXXXX") || return 1
    if ! cp -a "$source"/. "$stage"/; then
        _remove_monitor_seed_path "$stage"
        return 1
    fi
    rm -f "$stage/.gitkeep" 2>/dev/null || true

    _remove_monitor_seed_path "$MONITOR_SEED_BACKUP"
    if [ -e "$target" ] || [ -L "$target" ]; then
        if ! mv "$target" "$MONITOR_SEED_BACKUP"; then
            _remove_monitor_seed_path "$stage"
            return 1
        fi
    fi
    if mv "$stage" "$target"; then
        _remove_monitor_seed_path "$MONITOR_SEED_BACKUP"
        return 0
    fi

    _remove_monitor_seed_path "$stage"
    if [ -e "$MONITOR_SEED_BACKUP" ] || [ -L "$MONITOR_SEED_BACKUP" ]; then
        mv "$MONITOR_SEED_BACKUP" "$target" 2>/dev/null || true
    fi
    return 1
}

# Recover a seed activation interrupted between the old-tree rename and the
# new-tree activation. Both locations are on the same filesystem.
if { [ -e "$MONITOR_SEED_BACKUP" ] || [ -L "$MONITOR_SEED_BACKUP" ]; } && \
   [ ! -e "$MONITOR_WEB_DIR" ] && [ ! -L "$MONITOR_WEB_DIR" ]; then
    mv "$MONITOR_SEED_BACKUP" "$MONITOR_WEB_DIR"
elif [ -e "$MONITOR_SEED_BACKUP" ] || [ -L "$MONITOR_SEED_BACKUP" ]; then
    _remove_monitor_seed_path "$MONITOR_SEED_BACKUP"
fi

# Older images exposed the source tree through a direct symlink. Remove only
# that link through the staged activation below. monitor.sh now publishes
# source -> web as separate trees.
if [ -L "$MONITOR_WEB_DIR" ]; then
    _old_monitor_source=$(readlink -f "$MONITOR_WEB_DIR" 2>/dev/null || true)
    if [ -n "$_old_monitor_source" ] && [ -d "$_old_monitor_source" ]; then
        if ! _seed_monitor_web_tree "$_old_monitor_source" "$MONITOR_WEB_DIR"; then
            echo "ERROR: legacy monitor report tree could not be migrated; source data was retained" >&2
            exit 1
        fi
    else
        echo "ERROR: legacy monitor report link has no readable source; refusing partial migration" >&2
        exit 1
    fi
fi
mkdir -p "$MONITOR_SOURCE_DIR" "$MONITOR_WEB_DIR"
if [ ! -f "$MONITOR_WEB_DIR/.nfa-current.json" ] && \
   find "$MONITOR_SOURCE_DIR" -mindepth 1 -maxdepth 1 ! -name .gitkeep \
       -print -quit 2>/dev/null | grep -q .; then
    if ! _seed_monitor_web_tree "$MONITOR_SOURCE_DIR" "$MONITOR_WEB_DIR"; then
        echo "ERROR: last-known-good monitor reports could not be seeded into the web tree" >&2
        exit 1
    fi
fi

# The web root itself, not only the managed children below: the collectors
# publish atomically by creating a temporary sibling directly inside it, which
# needs write permission on the directory. Keeps the container at parity with
# install.sh, where a bind-mounted web root arrives owned by the host.
install -d -o nfa -g www-data -m 775 /var/www/html

for dir in "$MONITOR_SOURCE_DIR" \
           /home/nfa/nfa/monitor-results/fabric-tables \
           /home/nfa/nfa/lldp-results \
           /home/nfa/nfa/alert-states \
           /var/www/html/hstr \
           /var/www/html/configs \
           /var/www/html/monitor-results \
           /var/www/html/topology; do
    mkdir -p "$dir"
    chown -R nfa:www-data "$dir"
    chmod 775 "$dir"
done
# As install.sh does: a volume of the host may be open to its other accounts.
chmod 770 /var/www/html/hstr /var/www/html/configs /var/www/html/monitor-results

# The LLDP check publishes its report and the topology map into the web root,
# which an update and a new container both replace. Until the next check the
# LLDP page and the topology would be empty, and a deployment whose collection
# schedule is off stays that way. Put back what the last check kept; a file
# that is being served is never touched. With its own time: the pages show that
# of the file as the time of the scan.
_restore_lldp_publication() {
    local kept="$1" served="$2" staged
    if [ -L "$kept" ] || [ ! -f "$kept" ] || [ ! -s "$kept" ]; then
        return 1
    fi
    if [ -e "$served" ] || [ -L "$served" ]; then
        return 1
    fi
    staged=$(mktemp "$(dirname "$served")/.nfa-restore.XXXXXXXXXX") || return 1
    if cp --preserve=timestamps -- "$kept" "$staged" && chown nfa:www-data "$staged" &&
       chmod 664 "$staged" && mv -fT -- "$staged" "$served"; then
        return 0
    fi
    rm -f -- "$staged"
    return 1
}

LLDP_KEPT_DIR=/home/nfa/nfa/lldp-results
LLDP_RESTORED=""
for _lldp_pair in \
        "lldp_results.ini:/var/www/html/lldp_results.ini" \
        "problems-lldp_results.ini:/var/www/html/problems-lldp_results.ini" \
        "topology.js:/var/www/html/topology/topology.js"; do
    if _restore_lldp_publication \
            "$LLDP_KEPT_DIR/${_lldp_pair%%:*}" "${_lldp_pair#*:}"; then
        LLDP_RESTORED="$LLDP_RESTORED ${_lldp_pair%%:*}"
    fi
done
if [ -n "$LLDP_RESTORED" ]; then
    echo "✓ Restored the last LLDP publication into the web root:$LLDP_RESTORED"
fi
unset _lldp_pair

# Device-command and Fabric API locks are shared by the nfa CLI/AI process
# and the www-data CGI worker. setgid preserves www-data on newly created lock
# inodes; normalize legacy 0600/0640 files on every container start.
FABRIC_LOCK_DIR=/var/www/html/.locks
install -d -o nfa -g www-data -m 2770 "$FABRIC_LOCK_DIR"
find "$FABRIC_LOCK_DIR" -mindepth 1 -maxdepth 1 -type f -name '*.lock' \
    -exec chown nfa:www-data {} +
find "$FABRIC_LOCK_DIR" -mindepth 1 -maxdepth 1 -type f -name '*.lock' \
    -exec chmod 660 {} +

# ─── Persistent provisioning artifacts ───
GENERATED_CONFIGS_DIR=/var/www/html/generated_config_folder
PROVISION_UPLOAD_DIR=/var/www/html/provision-uploads
mkdir -p "$GENERATED_CONFIGS_DIR" "$PROVISION_UPLOAD_DIR"
chown -R nfa:www-data "$GENERATED_CONFIGS_DIR" "$PROVISION_UPLOAD_DIR"
find "$GENERATED_CONFIGS_DIR" "$PROVISION_UPLOAD_DIR" -type d -exec chmod 775 {} +
chmod 770 "$GENERATED_CONFIGS_DIR"
find "$GENERATED_CONFIGS_DIR" -type f -exec chmod 664 {} +
find "$PROVISION_UPLOAD_DIR" -type f -exec chmod 664 {} +

_publish_provision_link() {
    local name="$1" root_path="/var/www/html/$1"
    if [ -e "$root_path" ] || [ -L "$root_path" ]; then
        rm -f -- "$root_path"
    fi
    ln -s "provision-uploads/$name" "$root_path"
}

_migrate_legacy_provision_file() {
    local legacy="$1" name destination stage
    name=$(basename "$legacy")
    destination="$PROVISION_UPLOAD_DIR/$name"
    [ -f "$legacy" ] && [ ! -L "$legacy" ] || return 0

    if [ ! -e "$destination" ] && [ ! -L "$destination" ]; then
        stage=$(mktemp "$PROVISION_UPLOAD_DIR/.${name}.migrate.XXXXXXXX") || return 1
        if ! cp -p "$legacy" "$stage" || ! cmp -s "$legacy" "$stage"; then
            rm -f "$stage"
            echo "ERROR: legacy provisioning file could not be copied safely: $legacy" >&2
            return 1
        fi
        mv "$stage" "$destination"
    elif ! cmp -s "$legacy" "$destination"; then
        echo "ERROR: conflicting persistent provisioning file: $name" >&2
        return 1
    fi
    rm -f "$legacy"
    _publish_provision_link "$name"
}

# Move OS images left in the legacy writable container layer into the named
# volume without deleting the source until a byte-for-byte copy is present.
for legacy_image in /var/www/html/*.bin /var/www/html/*.img /var/www/html/*.iso; do
    [ -e "$legacy_image" ] || continue
    _migrate_legacy_provision_file "$legacy_image"
done

# Preserve the active generic ONIE waterfall aliases in the same volume. Old
# aliases pointed directly at the image name; root links now point at the
# persistent alias, which in turn remains relative to its image in the volume.
for onie_alias in onie-installer-x86_64 onie-installer-x86_64-mlnx onie-installer; do
    root_alias="/var/www/html/$onie_alias"
    persistent_alias="$PROVISION_UPLOAD_DIR/$onie_alias"
    if [ -L "$root_alias" ]; then
        alias_target=$(basename "$(readlink "$root_alias")")
        if [ "$alias_target" != "$onie_alias" ] && \
           [ -e "$PROVISION_UPLOAD_DIR/$alias_target" ]; then
            ln -sfn "$alias_target" "$persistent_alias"
        fi
        rm -f "$root_alias"
    elif [ -f "$root_alias" ]; then
        _migrate_legacy_provision_file "$root_alias"
    fi
    if [ -e "$persistent_alias" ] || [ -L "$persistent_alias" ]; then
        _publish_provision_link "$onie_alias"
    fi
done

# Re-publish every persisted image at the historical web-root URL expected by
# ONIE and cumulus-ztp.sh.
for stored_image in "$PROVISION_UPLOAD_DIR"/*.bin \
                    "$PROVISION_UPLOAD_DIR"/*.img \
                    "$PROVISION_UPLOAD_DIR"/*.iso; do
    [ -e "$stored_image" ] || continue
    _publish_provision_link "$(basename "$stored_image")"
done

# ─── Cache files (assets.sh, fabric-scan.sh, provision, AI need these writable by nfa) ───
# The discovery cache is operational Provision state rather than image content.
# Keep it in its own named volume while retaining a legacy direct bind mount.

# Persist the operator's DHCP service preference across container recreation.
# DHCP_AUTOSTART is only a first-run seed: afterwards the Provision API writes
# exactly "running\n" or "stopped\n" to this shared state file.
DHCP_DESIRED_STATE_FILE="$PROVISION_STATE_DIR/dhcp-desired-state"

_write_dhcp_desired_state() {
    local state="$1" temporary
    case "$state" in
        running|stopped) ;;
        *) return 1 ;;
    esac
    temporary=$(mktemp "$PROVISION_STATE_DIR/.dhcp-desired-state.XXXXXXXX")
    printf '%s\n' "$state" > "$temporary"
    chown nfa:www-data "$temporary" 2>/dev/null || true
    chmod 660 "$temporary"
    mv -f "$temporary" "$DHCP_DESIRED_STATE_FILE"
}

if [ ! -e "$DHCP_DESIRED_STATE_FILE" ]; then
    case "${DHCP_AUTOSTART:-false}" in
        true) _write_dhcp_desired_state running ;;
        false|'') _write_dhcp_desired_state stopped ;;
        *)
            echo "⚠ Invalid DHCP_AUTOSTART value '${DHCP_AUTOSTART}'; defaulting to stopped" >&2
            _write_dhcp_desired_state stopped
            ;;
    esac
fi
DHCP_DESIRED_STATE=$(cat "$DHCP_DESIRED_STATE_FILE" 2>/dev/null || true)
case "$DHCP_DESIRED_STATE" in
    running|stopped) ;;
    *)
        echo "⚠ Invalid persistent DHCP desired state; resetting safely to stopped" >&2
        DHCP_DESIRED_STATE=stopped
        _write_dhcp_desired_state stopped
        ;;
esac
chown nfa:www-data "$DHCP_DESIRED_STATE_FILE" 2>/dev/null || true
chmod 660 "$DHCP_DESIRED_STATE_FILE" 2>/dev/null || true
export NFA_DHCP_DESIRED_STATE_FILE="$DHCP_DESIRED_STATE_FILE"

_persist_provision_state_file() {
    local name="$1" app_path="$2" default_content="$3"
    local persistent="$PROVISION_STATE_DIR/$name" resolved=""

    if _is_direct_mount "$app_path"; then
        echo "  ✓ Legacy direct mount retained: $app_path"
        return 0
    fi
    if [ ! -e "$persistent" ]; then
        if [ -e "$app_path" ] || [ -L "$app_path" ]; then
            resolved=$(readlink -f "$app_path" 2>/dev/null || true)
            if [ -n "$resolved" ] && [ -f "$resolved" ]; then
                cp -a "$resolved" "$persistent"
            else
                printf '%s\n' "$default_content" > "$persistent"
            fi
        else
            printf '%s\n' "$default_content" > "$persistent"
        fi
    fi
    rm -f "$app_path"
    ln -s "$persistent" "$app_path"
    chown nfa:www-data "$persistent" 2>/dev/null || true
    chmod 664 "$persistent" 2>/dev/null || true
}

_persist_provision_state_file discovery-cache.json /var/www/html/discovery-cache.json '{}'

for f in /var/www/html/device-cache.json /var/www/html/fabric-scan-cache.json /var/www/html/discovery-cache.json /var/www/html/inventory.json; do
    [ ! -f "$f" ] && echo '{}' > "$f"
    chown nfa:www-data "$f"
    chmod 664 "$f"
done

# ─── Generated configs dir + serial mapping (ZTP config resolution) ───
mkdir -p /var/www/html/generated_config_folder
chown nfa:www-data /var/www/html/generated_config_folder
chmod 770 /var/www/html/generated_config_folder
if [ ! -f /var/www/html/serial-mapping.txt ]; then
    printf '# Serial → Hostname mapping for ZTP config resolution\n# Format: SERIAL_NUMBER  HOSTNAME\n\n' > /var/www/html/serial-mapping.txt
fi
chown nfa:www-data /var/www/html/serial-mapping.txt
chmod 664 /var/www/html/serial-mapping.txt

# ─── Auth Setup (self-healing: recreate if missing) ───
if [ ! -f /etc/nfa-users.conf ]; then
    echo "  Creating default users file..."
    ADMIN_HASH=$(echo -n "admin" | openssl dgst -sha256 | awk '{print $2}')
    OPERATOR_HASH=$(echo -n "operator" | openssl dgst -sha256 | awk '{print $2}')
    echo "admin:$ADMIN_HASH:admin" > /etc/nfa-users.conf
    echo "operator:$OPERATOR_HASH:operator" >> /etc/nfa-users.conf
    echo "  ⚠ Default credentials: admin/admin, operator/operator"
fi
chmod 600 /etc/nfa-users.conf
chown www-data:www-data /etc/nfa-users.conf
mkdir -p /var/lib/nfa/sessions
mkdir -p /var/lib/nfa/upgrade-jobs
mkdir -p /var/lib/nfa/ai
mkdir -p /var/lib/nfa/provision-jobs
mkdir -p /var/lib/nfa/lldp-jobs
mkdir -p /var/lib/nfa/assets-jobs
mkdir -p /var/lib/nfa/triggers
# Keep the persistent Provision state out of the broad runtime-state chown.
# In particular, config-write recovery journals must retain their nfa owner
# across container recreation.  Do not recursively rewrite unrelated files in
# the shared Provision volume.
chown www-data:www-data /var/lib/nfa
for runtime_state in /var/lib/nfa/*; do
    [ "$runtime_state" = "$PROVISION_STATE_DIR" ] && continue
    chown -R www-data:www-data "$runtime_state"
done
chown nfa:www-data /var/lib/nfa/upgrade-jobs
chown nfa:www-data /var/lib/nfa/ai
chown nfa:www-data /var/lib/nfa/provision-jobs
chown nfa:www-data /var/lib/nfa/lldp-jobs
chown nfa:www-data /var/lib/nfa/assets-jobs
chown nfa:www-data /var/lib/nfa/triggers
chmod 700 /var/lib/nfa/sessions
chmod 2775 /var/lib/nfa/upgrade-jobs
chmod 2770 /var/lib/nfa/ai
chmod 2770 /var/lib/nfa/provision-jobs
chmod 2770 /var/lib/nfa/lldp-jobs
chmod 2770 /var/lib/nfa/assets-jobs
chmod 2770 /var/lib/nfa/triggers

_prepare_shared_lock_files /var/lib/nfa/ssh-key.lock

# A Docker image update replaces application code before the persistent
# upgrade-jobs volume is mounted. Reconcile only expired pre-schema records
# here, using the same root-owned implementation as native install.sh. Current
# schema-v2 jobs remain untouched and are resumed by the scheduler below. Run
# this unconditionally: a .json symlink/FIFO/directory is itself unsafe state
# and must not bypass validation merely because `find -type f` ignores it.
if [ -L "$INSTALL_LIBRARY" ] || [ ! -f "$INSTALL_LIBRARY" ] || \
   [ "$(stat -c '%u:%g:%a' -- "$INSTALL_LIBRARY" 2>/dev/null || true)" != "0:0:755" ]; then
    echo "ERROR: root-owned NFA install library is missing or unsafe; rebuild the image" >&2
    exit 1
fi
echo "  Checking persistent Provision upgrade state..."
RECONCILE_DEVICES_FILE=/home/nfa/nfa/devices.yaml
RECONCILE_INVENTORY_FILE=/var/www/html/inventory.json
for reconcile_name in devices inventory; do
    if [ "$reconcile_name" = devices ]; then
        reconcile_path="$RECONCILE_DEVICES_FILE"
    else
        reconcile_path="$RECONCILE_INVENTORY_FILE"
    fi
    if [ -L "$reconcile_path" ]; then
        reconcile_resolved="$(readlink -f -- "$reconcile_path" 2>/dev/null || true)"
        case "$reconcile_resolved" in
            "$CONFIG_DIR"/*) ;;
            *)
                echo "ERROR: managed Provision input points outside $CONFIG_DIR: $reconcile_path" >&2
                exit 1
                ;;
        esac
        if [ ! -f "$reconcile_resolved" ] || [ -L "$reconcile_resolved" ]; then
            echo "ERROR: managed Provision input is not a regular file: $reconcile_path" >&2
            exit 1
        fi
        if [ "$reconcile_name" = devices ]; then
            RECONCILE_DEVICES_FILE="$reconcile_resolved"
        else
            RECONCILE_INVENTORY_FILE="$reconcile_resolved"
        fi
    fi
done
if ! (
    export NFA_INSTALL_LIB_ONLY=true
    export NFA_TEST_NO_SUDO=true
    export NFA_RECONCILE_ALLOW_CURRENT_INCOMPLETE=true
    export NFA_INSTALL_DIR=/home/nfa/nfa
    export NFA_DIR=/home/nfa/nfa
    export NFA_USER=nfa
    export WEB_ROOT=/var/www/html
    export NFA_RECONCILE_DEVICES_FILE="$RECONCILE_DEVICES_FILE"
    export NFA_RECONCILE_INVENTORY_FILE="$RECONCILE_INVENTORY_FILE"
    # shellcheck disable=SC1090
    source "$INSTALL_LIBRARY"
    reconcile_stale_legacy_upgrade_jobs /var/lib/nfa/upgrade-jobs || exit 1
    verify_upgrade_jobs_runtime_compatible /var/lib/nfa/upgrade-jobs || exit 1
); then
    echo "ERROR: persistent Provision upgrade state is not compatible with this image" >&2
    echo "       Originals were retained; inspect the reported job before restarting." >&2
    exit 1
fi
echo "✓ Persistent Provision upgrade state verified"

# Migrate legacy Ask-AI state out of the nginx document root. Move only when
# the private destination does not already exist, then remove the public copy.
for ai_state_mapping in \
    "ai-analysis.json:analysis.json" \
    "ai-learnings.json:learnings.json" \
    "ai-analysis-snapshot.json:analysis-snapshot.json"; do
    legacy_ai_state="/var/www/html/${ai_state_mapping%%:*}"
    private_ai_state="/var/lib/nfa/ai/${ai_state_mapping#*:}"
    if [ -f "$legacy_ai_state" ] && {
        [ ! -s "$private_ai_state" ] ||
        grep -Eq '^[[:space:]]*(\{\}|\[\])[[:space:]]*$' "$private_ai_state" 2>/dev/null
    }; then
        mv -f "$legacy_ai_state" "$private_ai_state"
    elif [ -f "$legacy_ai_state" ]; then
        rm -f "$legacy_ai_state"
    fi
done
[ -f /var/lib/nfa/ai/analysis.json ] || printf '{}\n' > /var/lib/nfa/ai/analysis.json
[ -f /var/lib/nfa/ai/learnings.json ] || printf '[]\n' > /var/lib/nfa/ai/learnings.json
[ -f /var/lib/nfa/ai/analysis-snapshot.json ] || printf '{}\n' > /var/lib/nfa/ai/analysis-snapshot.json
chown nfa:www-data /var/lib/nfa/ai/*.json
chmod 660 /var/lib/nfa/ai/*.json
echo "✓ Authentication ready"

# ─── Cap of the logs ───
# dhcpd -d appends to /var/log/nfa/dhcpd.log for as long as the container
# lives, as nginx does to its own logs, and the image has neither rsyslog nor
# logrotate. Cron runs this helper once a day: a log over 20 MiB is cut down to
# its last 5 MiB, from the first complete line on. All writers (of dhcpd the
# start further down and Provision's restart) open the file for appending, so it
# is shortened in place: the inode stays, and they go on writing at the new end.
_render_dhcp_log_trim() {
    cat > "$1" << 'TRIM'
#!/usr/bin/python3
# NFA Docker log cap. Generated by docker-entrypoint.sh.
import os
import sys

MAX_BYTES = 20 * 1024 * 1024
KEEP_BYTES = 5 * 1024 * 1024

for path in sys.argv[1:]:
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except FileNotFoundError:
        continue
    with os.fdopen(descriptor, "r+b") as log:
        size = os.fstat(descriptor).st_size
        if size > MAX_BYTES:
            # One byte more than is kept is read: when that byte ends a line,
            # the kept part already begins with a complete one.
            log.seek(size - KEEP_BYTES - 1)
            kept = log.read().partition(b"\n")[2]
            log.seek(0)
            log.write(kept)
            log.truncate()
TRIM
    chmod 755 "$1"
}
_render_dhcp_log_trim /usr/local/libexec/nfa-dhcp-log-trim

# ─── Proxy ───
# Docker passes the proxy of its client configuration on to every container.
# What the services ask on their own loopback is not for that proxy. cron and
# sudo start programs without the environment of the container, but read
# /etc/environment: the alerts, the hourly analysis and the download of an
# update take the proxy from there, as the pages take it from here. So do the
# playbooks with settings such as ANSIBLE_HOST_KEY_CHECKING.
_proxy_settings() {
    local name
    for name in http_proxy https_proxy no_proxy HTTP_PROXY HTTPS_PROXY NO_PROXY \
        $(compgen -e | grep '^ANSIBLE_' | grep -vx 'ANSIBLE_DIR'); do
        [ -z "${!name:-}" ] || printf '%s=%s\n' "$name" "${!name}"
    done
}
if [ -n "${http_proxy:-}${https_proxy:-}${HTTP_PROXY:-}${HTTPS_PROXY:-}" ]; then
    no_proxy="${no_proxy:-${NO_PROXY:-}}"
    case ",$no_proxy," in
        ',*,'|*,127.0.0.1,*) ;;
        *) no_proxy="${no_proxy:+$no_proxy,}localhost,127.0.0.1" ;;
    esac
    export no_proxy NO_PROXY="$no_proxy"
fi
_environment=$(grep -viE '^((https?|no)_proxy|ansible_[a-z0-9_]+)=' /etc/environment 2>/dev/null || true; _proxy_settings)
printf '%s\n' "$_environment" > /etc/environment
# The CA of a company, for a proxy that looks into TLS. What is copied into the
# list of the container is gone with its next image; this folder stays.
_trust_company_ca() {
    local folder="$SYSTEM_CONFIG_DIR/ca" store=/usr/local/share/ca-certificates staged file pem count=0
    if [ ! -d "$folder" ]; then
        mkdir -p "$folder" && chown root:root "$folder" && chmod 755 "$folder" || return 1
    fi
    # The web server may write beside this folder and could put another in its
    # place. The files keep the owner they have on the host with "docker cp".
    if [ "$(stat -c %u "$folder")" != 0 ] && ! mountpoint -q "$folder"; then
        echo "WARNING: $folder does not belong to root; the CA certificates in it are not trusted" >&2
        folder=/nonexistent
    fi
    staged=$(mktemp -d) || return 1
    for file in "$folder"/*; do
        [ -f "$file" ] || continue
        case "${file,,}" in *.crt|*.cer|*.pem) ;; *)
            echo "WARNING: $file is not read: its name has to end in .crt, .cer or .pem" >&2
            continue ;;
        esac
        # Every certificate of the file, or one in the binary form of Windows
        pem=$(openssl crl2pkcs7 -nocrl -certfile "$file" 2>/dev/null | openssl pkcs7 -print_certs 2>/dev/null) || true
        case "$pem" in *"BEGIN CERTIFICATE"*) ;; *) pem=$(openssl x509 -inform DER -in "$file" 2>/dev/null) || true ;; esac
        case "$pem" in *"BEGIN CERTIFICATE"*) ;; *)
            echo "WARNING: $file holds no certificate" >&2
            continue ;;
        esac
        # One file for each: the links that OpenSSL looks for lead to single ones
        printf '%s\n' "$pem" | awk -v out="$staged/nfa-ca-" -v n="$count" '
            /BEGIN CERTIFICATE/ { name = out sprintf("%03d", ++n) ".crt" }
            name != "" { print > name }
            /END CERTIFICATE/ { close(name); name = "" }' || { rm -rf "$staged"; return 1; }
        count=$(find "$staged" -name 'nfa-ca-*.crt' | wc -l)
    done
    if [ "$(cat "$staged"/nfa-ca-*.crt 2>/dev/null)" != "$(cat "$store"/nfa-ca-*.crt 2>/dev/null)" ]; then
        rm -f "$store"/nfa-ca-*.crt
        [ "$count" = 0 ] || install -m 644 "$staged"/nfa-ca-*.crt "$store/"
        update-ca-certificates --fresh >/dev/null 2>&1 || { rm -rf "$staged"; return 1; }
    fi
    rm -rf "$staged"
    [ "$count" = 0 ] || echo "  CA certificates from system-config/ca: $count"
}
_trust_company_ca || echo "WARNING: the CA certificates in $SYSTEM_CONFIG_DIR/ca could not be added" >&2

# requests, which sends the alerts, trusts a list of its own. The CA that
# somebody adds for a proxy that looks into TLS is in the list of the system,
# which curl and the AI use.
if _certificates=$(python3 -m certifi 2>/dev/null) && [ -s /etc/ssl/certs/ca-certificates.crt ]; then
    ln -sf /etc/ssl/certs/ca-certificates.crt "$_certificates" || true
fi

# ─── Cron Setup ───
# nfa = assets.sh + check-lldp.sh + monitor.sh + fabric-scan.sh + alerts
# nfa-trigger = web UI refresh buttons (Refresh Assets, Refresh LLDP, etc.)
# Honor allowlisted schedules from persistent nfa.conf.
if ! NFA_CONFIG_ASSIGNMENTS=$(/usr/local/bin/nfa-config --require-config \
    --require-key NFA_DIR --require-key NFA_USER --require-key WEB_ROOT); then
    echo "ERROR: unable to load /etc/nfa.conf through nfa-config" >&2
    exit 1
fi
eval "$NFA_CONFIG_ASSIGNMENTS"
NFA_CRON="${NFA_CRON:-*/10 * * * *}"
GETCONF_CRON="${GETCONF_CRON:-0 */12 * * *}"
if ! /usr/local/bin/nfa-config --validate-cron "$NFA_CRON"; then
    echo "ERROR: invalid NFA_CRON schedule: $NFA_CRON" >&2
    exit 1
fi
if ! /usr/local/bin/nfa-config --validate-cron "$GETCONF_CRON"; then
    echo "ERROR: invalid GETCONF_CRON schedule: $GETCONF_CRON" >&2
    exit 1
fi
cat > /etc/cron.d/nfa << CRON
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# NFA full run (assets + lldp + monitor + alerts)
$NFA_CRON nfa NFA_MONITOR_LOCK_WAIT_SECONDS=300 /usr/local/bin/nfa > /dev/null 2>&1
# Web trigger daemon (handles Refresh buttons from UI) - every minute
* * * * * nfa /usr/local/bin/nfa-trigger > /dev/null 2>&1
* * * * * www-data /usr/local/bin/nfa-provision-scheduler > /dev/null 2>&1
# Fabric scan (topology data for search) - every minute, after the full
# collector has had 30 seconds to claim the shared pipeline lock.
* * * * * nfa /bin/sleep 30 && cd /home/nfa/nfa && ./fabric-scan.sh > /dev/null 2>&1
# Config backup
$GETCONF_CRON nfa /usr/local/bin/get-conf > /dev/null 2>&1
# Cap of the logs (over 20 MiB: keep the last 5 MiB) - daily at 04:17
17 4 * * * root /usr/local/libexec/nfa-dhcp-log-trim /var/log/nfa/dhcpd.log /var/log/nginx/access.log /var/log/nginx/error.log > /dev/null 2>&1
CRON
# Native-install parity: daily Ansible-diff scan, only when an Ansible
# directory with playbooks/ is configured at container start.
if [ -n "${ANSIBLE_DIR:-}" ] && [ "$ANSIBLE_DIR" != "NoNe" ] && \
   [ -d "$ANSIBLE_DIR" ] && [ -d "$ANSIBLE_DIR/playbooks" ]; then
    chmod +x /home/nfa/nfa/fabric-scan-cron.sh 2>/dev/null || true
    cat >> /etc/cron.d/nfa << CRON
# Fabric scan (Ansible diff check) - daily at 03:33
33 3 * * * nfa /home/nfa/nfa/fabric-scan-cron.sh > /dev/null 2>&1
CRON
fi
chmod 644 /etc/cron.d/nfa

# ─── DHCP Server Setup ───
# Ensure DHCP directories and files exist
mkdir -p /var/lib/dhcp /etc/dhcp
touch /var/lib/dhcp/dhcpd.leases
chown root:www-data /var/lib/dhcp /var/lib/dhcp/dhcpd.leases
chmod 775 /var/lib/dhcp
chmod 664 /var/lib/dhcp/dhcpd.leases
[ ! -f /etc/dhcp/dhcpd.hosts ] && touch /etc/dhcp/dhcpd.hosts
chown nfa:www-data /etc/dhcp/dhcpd.hosts
chmod 664 /etc/dhcp/dhcpd.hosts

# Default display/post-provision settings in nfa.conf (if not present)
for key_val in "NFA_HOSTNAME=nfa" "AUTO_BASE_CONFIG=true" \
               "AUTO_ZTP_DISABLE=true" "AUTO_SET_HOSTNAME=true"; do
    key="${key_val%%=*}"
    _set_nfa_conf_value "$key" "${key_val#*=}" true
done

_docker_dhcp_is_managed() {
    grep -Eq '^# /etc/dhcp/dhcpd\.conf - Generated by NFA( Provision)?$' \
        /etc/dhcp/dhcpd.conf 2>/dev/null
}

_docker_dhcp_is_packaged_sample() {
    [ ! -s /etc/dhcp/dhcpd.conf ] && return 0
    grep -Eq '^[[:space:]]*option[[:space:]]+domain-name[[:space:]]+"example\.org";' \
        /etc/dhcp/dhcpd.conf || return 1
    ! grep -Eq '^[[:space:]]*(subnet|shared-network|host|include)[[:space:]]' \
        /etc/dhcp/dhcpd.conf
}

_render_docker_dhcp_config() {
    local output="$1" server_ip="$2" network
    # Mask and router as this server has them itself. Of an address that is not its own nobody knows them
    network=$(python3 /home/nfa/nfa/dhcp_first_pool.py "$server_ip" 2>/dev/null) ||
        network=$(sed -E 's/^(.*)\.[0-9]+$/subnet \1.0 netmask 255.255.255.0 {\n  range \1.210 \1.249;\n  option routers \1.1;/' <<< "$server_ip")
    cat > "$output" << DHCPEOF
# /etc/dhcp/dhcpd.conf - Generated by NFA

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

#NFA pool name="Pool-1"
${network}
  option www-server ${server_ip};
  option default-url "http://${server_ip}/";
  option cumulus-provision-url "http://${server_ip}/cumulus-ztp.sh";
  default-lease-time 172800;
  max-lease-time     345600;
}

include "/etc/dhcp/dhcpd.hosts";
DHCPEOF
}

_install_docker_dhcp_config() {
    local server_ip="$1" backup_existing="${2:-false}"
    local temp_file target_file staged_file backup_file
    # Ubuntu's dhcpd AppArmor profile can read /etc/dhcp but not /tmp.
    temp_file=$(mktemp /etc/dhcp/.nfa-dhcp-render.XXXXXXXX)
    _render_docker_dhcp_config "$temp_file" "$server_ip"
    # The rendered config is local, but its include may still resolve through
    # the persistent system-config volume. Use the guard's direct runtime
    # snapshot so path-confined dhcpd never follows that source symlink.
    if ! /usr/local/libexec/nfa-dhcpd-guard --nfa-validate-only \
            -cf "$temp_file" >/dev/null 2>&1; then
        echo "ERROR: generated Docker DHCP configuration failed dhcpd -t" >&2
        rm -f "$temp_file"
        return 1
    fi

    # A single-file bind mount cannot be replaced atomically.  If the exact
    # generated bytes are already installed this is a no-op; otherwise fail
    # before a backup, chmod, truncate, or any other live-target mutation.
    if _is_direct_mount /etc/dhcp/dhcpd.conf; then
        if cmp -s "$temp_file" /etc/dhcp/dhcpd.conf; then
            rm -f "$temp_file"
            return 0
        fi
        echo "ERROR: /etc/dhcp/dhcpd.conf is a legacy single-file Docker mount and needs an update." >&2
        echo "       The live file was not modified. Remove that file mount and use the" >&2
        echo "       nfa-system-config directory/named volume at" >&2
        echo "       /home/nfa/nfa/system-config, then restart." >&2
        rm -f "$temp_file"
        return 1
    fi

    target_file=$(readlink -f /etc/dhcp/dhcpd.conf 2>/dev/null || echo /etc/dhcp/dhcpd.conf)
    if [ "$backup_existing" = "true" ] && [ -s /etc/dhcp/dhcpd.conf ]; then
        backup_file="$(dirname "$target_file")/dhcpd.conf.pre-nfa-$(date +%Y%m%d-%H%M%S)-$$.bak"
        cp -p /etc/dhcp/dhcpd.conf "$backup_file" || {
            echo "ERROR: existing Docker DHCP config could not be backed up" >&2
            rm -f "$temp_file"
            return 1
        }
        echo "  Existing DHCP config backed up to: $backup_file"
    fi

    mkdir -p "$(dirname "$target_file")"
    staged_file=$(mktemp "$(dirname "$target_file")/.dhcpd.conf.new.XXXXXXXX")
    cp "$temp_file" "$staged_file"
    chown nfa:www-data "$staged_file"
    chmod 664 "$staged_file"
    sync -f "$staged_file"
    mv -f "$staged_file" "$target_file"
    sync -f "$(dirname "$target_file")"
    chown nfa:www-data /etc/dhcp/dhcpd.conf 2>/dev/null || true
    chmod 664 /etc/dhcp/dhcpd.conf
    rm -f "$temp_file"
}

_migrate_managed_dhcp_server_references() {
    local server_ip="$1" config=/etc/dhcp/dhcpd.conf hosts=/etc/dhcp/dhcpd.hosts
    local target hosts_target directory hosts_directory candidate hosts_candidate
    local validation_candidate validation_hosts config_changed=false hosts_changed=false
    local backup="" hosts_backup="" rollback_stage="" hosts_rollback_stage=""
    local timestamp activation_failed=false rollback_failed=false

    target=$(readlink -f "$config" 2>/dev/null || true)
    hosts_target=$(readlink -f "$hosts" 2>/dev/null || true)
    [ -n "$target" ] && [ -f "$target" ] && \
    [ -n "$hosts_target" ] && [ -f "$hosts_target" ] || {
        echo "ERROR: managed DHCP configuration/hosts target is unavailable" >&2
        return 1
    }
    directory=$(dirname "$target")
    hosts_directory=$(dirname "$hosts_target")
    candidate=$(mktemp "$directory/.dhcpd.conf.server-migration.XXXXXXXX") || {
        echo "ERROR: managed DHCP migration could not stage dhcpd.conf" >&2
        return 1
    }
    hosts_candidate=$(mktemp "$hosts_directory/.dhcpd.hosts.server-migration.XXXXXXXX") || {
        rm -f "$candidate"
        echo "ERROR: managed DHCP migration could not stage dhcpd.hosts" >&2
        return 1
    }
    if ! python3 - "$target" "$candidate" "$hosts_target" \
        "$hosts_candidate" "$server_ip" <<'PYTHON'
import ipaddress
import pathlib
import re
import sys
from urllib.parse import urlsplit, urlunsplit

config_source = pathlib.Path(sys.argv[1])
config_destination = pathlib.Path(sys.argv[2])
hosts_source = pathlib.Path(sys.argv[3])
hosts_destination = pathlib.Path(sys.argv[4])
server_ip = str(ipaddress.IPv4Address(sys.argv[5]))
directive = re.compile(
    r'(?P<prefix>(?<![A-Za-z0-9_-])option\s+'
    r'(?P<name>www-server|default-url|cumulus-provision-url)\s+)'
    r'(?P<value>"[^"\r\n]*"|[^\s;]+)(?P<suffix>\s*;)',
    re.IGNORECASE,
)

def without_comments(text):
    """Mask ISC # comments without changing offsets or quoted fragments."""
    output = list(text)
    quoted = [False] * len(text)
    quote = None
    escaped = False
    in_comment = False
    for index, character in enumerate(text):
        if in_comment:
            if character in '\r\n':
                in_comment = False
            else:
                output[index] = ' '
            continue
        if quote is not None:
            quoted[index] = True
            if escaped:
                escaped = False
            elif character == '\\':
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in "\"'":
            quote = character
            quoted[index] = True
        elif character == '#':
            output[index] = ' '
            in_comment = True
    return ''.join(output), quoted

def rewrite(source, destination):
    """Repoint the server host of the provisioning options that are present.

    Each occurrence is rewritten from its own value, so per-pool differences
    survive and a pool whose ZTP URL is empty keeps emitting no options at all:
    a config where every pool has provisioning off is valid and must not have
    options synthesised into it.
    """
    # dhcpd takes a comment in any encoding.
    text = source.read_text(encoding="utf-8", errors="surrogateescape")
    searchable, quoted = without_comments(text)
    output = []
    cursor = 0

    for match in directive.finditer(searchable):
        if quoted[match.start()]:
            continue
        name = match.group("name").lower()
        value_start, value_end = match.span("value")
        value = text[value_start:value_end].strip()
        if name == "www-server":
            ipaddress.IPv4Address(value)
            replacement = server_ip
        else:
            if len(value) < 2 or value[0] not in "\"'" or value[-1] != value[0]:
                raise SystemExit(f"unexpected {name} URL syntax")
            quote = value[0]
            parsed = urlsplit(value[1:-1])
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise SystemExit(f"invalid {name} URL")
            try:
                port = parsed.port
            except ValueError as exc:
                raise SystemExit(f"invalid {name} URL port: {exc}")
            try:
                literal_host = str(ipaddress.IPv4Address(parsed.hostname))
            except ipaddress.AddressValueError:
                # Preserve operator DNS URLs exactly. The runtime guard checks
                # that their A record still targets the selected server IP.
                replacement = value
            else:
                if literal_host == server_ip:
                    replacement = value
                else:
                    netloc = server_ip + ((":" + str(port)) if port is not None else "")
                    replacement = quote + urlunsplit((
                        parsed.scheme, netloc, parsed.path,
                        parsed.query, parsed.fragment,
                    )) + quote
        output.append(text[cursor:value_start])
        output.append(replacement)
        cursor = value_end
    output.append(text[cursor:])
    destination.write_text("".join(output), encoding="utf-8", errors="surrogateescape")

rewrite(config_source, config_destination)
rewrite(hosts_source, hosts_destination)
PYTHON
    then
        rm -f "$candidate" "$hosts_candidate"
        echo "ERROR: managed DHCP server-reference migration could not be rendered" >&2
        return 1
    fi

    cmp -s "$candidate" "$target" || config_changed=true
    cmp -s "$hosts_candidate" "$hosts_target" || hosts_changed=true
    if [[ "$config_changed" == "false" && "$hosts_changed" == "false" ]]; then
        rm -f "$candidate" "$hosts_candidate"
        return 0
    fi
    if { [[ "$config_changed" == "true" ]] && _is_direct_mount "$config"; } || \
       { [[ "$hosts_changed" == "true" ]] && _is_direct_mount "$hosts"; }; then
        rm -f "$candidate" "$hosts_candidate"
        echo "ERROR: managed DHCP config/hosts direct bind mount cannot be migrated atomically." >&2
        echo "       Save a validated config from Provision before starting DHCP." >&2
        return 1
    fi

    # Validate both candidates from /etc/dhcp, which the packaged AppArmor
    # profile permits, before replacing either persistent target.
    validation_candidate=$(mktemp /etc/dhcp/.nfa-dhcp-validation.XXXXXXXX) || {
        rm -f "$candidate" "$hosts_candidate"
        return 1
    }
    validation_hosts=$(mktemp /etc/dhcp/.nfa-dhcp-hosts-validation.XXXXXXXX) || {
        rm -f "$candidate" "$hosts_candidate" "$validation_candidate"
        return 1
    }
    if ! cp "$hosts_candidate" "$validation_hosts"; then
        rm -f "$candidate" "$hosts_candidate" "$validation_candidate" \
            "$validation_hosts"
        return 1
    fi
    if ! python3 - "$candidate" "$validation_candidate" "$hosts_target" \
        "$validation_hosts" <<'PYTHON'
import os
import pathlib
import re
import sys

source = pathlib.Path(sys.argv[1])
destination = pathlib.Path(sys.argv[2])
live_hosts = os.path.realpath(sys.argv[3])
staged_hosts = sys.argv[4]
pattern = re.compile(r'(^\s*include\s+")([^"]+)("\s*;)', re.MULTILINE)
count = 0

def replace(match):
    global count
    if os.path.realpath(match.group(2)) != live_hosts:
        return match.group(0)
    count += 1
    return match.group(1) + staged_hosts + match.group(3)

rendered = pattern.sub(replace, source.read_text(encoding="utf-8", errors="surrogateescape"))
if count != 1:
    raise SystemExit(f"managed hosts include count invalid: {count}")
destination.write_text(rendered, encoding="utf-8", errors="surrogateescape")
PYTHON
    then
        rm -f "$candidate" "$hosts_candidate" "$validation_candidate" \
            "$validation_hosts"
        echo "ERROR: managed DHCP validation candidate could not be rendered" >&2
        return 1
    fi
    if ! /usr/sbin/dhcpd -t -cf "$validation_candidate" >/dev/null 2>&1; then
        rm -f "$candidate" "$hosts_candidate" "$validation_candidate" \
            "$validation_hosts"
        echo "ERROR: migrated DHCP config/hosts failed dhcpd -t; originals retained" >&2
        return 1
    fi
    rm -f "$validation_candidate" "$validation_hosts"

    timestamp=$(date +%Y%m%d-%H%M%S)
    if [[ "$config_changed" == "true" ]]; then
        backup="$directory/dhcpd.conf.pre-server-migration-${timestamp}-$$.bak"
        cp -p "$target" "$backup" || activation_failed=true
        chown --reference="$target" "$candidate" 2>/dev/null || true
        chmod --reference="$target" "$candidate" 2>/dev/null || true
    fi
    if [[ "$hosts_changed" == "true" ]]; then
        hosts_backup="$hosts_directory/dhcpd.hosts.pre-server-migration-${timestamp}-$$.bak"
        cp -p "$hosts_target" "$hosts_backup" || activation_failed=true
        chown --reference="$hosts_target" "$hosts_candidate" 2>/dev/null || true
        chmod --reference="$hosts_target" "$hosts_candidate" 2>/dev/null || true
    fi
    if [[ "$activation_failed" == "true" ]]; then
        rm -f "$candidate" "$hosts_candidate"
        echo "ERROR: managed DHCP config/hosts backup failed; originals retained" >&2
        return 1
    fi

    if [[ "$hosts_changed" == "true" ]] && ! mv -f "$hosts_candidate" "$hosts_target"; then
        activation_failed=true
    fi
    if [[ "$config_changed" == "true" ]] && \
       { [[ "$activation_failed" == "true" ]] || ! mv -f "$candidate" "$target"; }; then
        activation_failed=true
    fi
    rm -f "$candidate" "$hosts_candidate"

    if [[ "$activation_failed" == "true" ]] || \
        ! /usr/local/libexec/nfa-dhcpd-guard \
            --nfa-validate-only -cf "$config" >/dev/null 2>&1; then
        if [[ "$config_changed" == "true" ]]; then
            if ! rollback_stage=$(mktemp "$directory/.dhcpd.conf.rollback.XXXXXXXX") || \
               ! cp -p "$backup" "$rollback_stage" || \
               ! mv -f "$rollback_stage" "$target"; then
                rollback_failed=true
            fi
        fi
        if [[ "$hosts_changed" == "true" ]]; then
            if ! hosts_rollback_stage=$(mktemp "$hosts_directory/.dhcpd.hosts.rollback.XXXXXXXX") || \
               ! cp -p "$hosts_backup" "$hosts_rollback_stage" || \
               ! mv -f "$hosts_rollback_stage" "$hosts_target"; then
                rollback_failed=true
            fi
        fi
        rm -f "$rollback_stage" "$hosts_rollback_stage"
        if [[ "$rollback_failed" == "true" ]]; then
            echo "ERROR: DHCP config/hosts migration failed and rollback was incomplete." >&2
            echo "       Retained backups: $backup $hosts_backup" >&2
        else
            echo "ERROR: DHCP config/hosts migration failed; retained backups restored" >&2
        fi
        return 1
    fi

    echo "✓ Managed DHCP server references migrated to $server_ip"
    [[ -z "$backup" ]] || echo "  Previous DHCP config backed up to: $backup"
    [[ -z "$hosts_backup" ]] || echo "  Previous DHCP hosts backed up to: $hosts_backup"
}

# Docker bridge networking cannot deliver DHCP broadcasts to a physical L2.
# Keep the default monitoring compose safe and require the Linux host-network
# provisioning compose to opt in with an explicit interface and server IP.
NFA_DHCP_MODE="${NFA_DHCP_MODE:-disabled}"
export NFA_DHCP_MODE
DHCP_RUNTIME_DIR=/run/nfa
DHCP_RUNTIME_STATE="$DHCP_RUNTIME_DIR/docker-dhcp-runtime.env"
mkdir -p "$DHCP_RUNTIME_DIR"
chown root:root "$DHCP_RUNTIME_DIR"
chmod 755 "$DHCP_RUNTIME_DIR"

_valid_ipv4() {
    python3 - "$1" <<'PYTHON'
import ipaddress
import sys

try:
    address = ipaddress.ip_address(sys.argv[1])
except ValueError:
    raise SystemExit(1)
raise SystemExit(0 if address.version == 4 and not address.is_unspecified else 1)
PYTHON
}

_write_dhcp_runtime_state() {
    local enabled="$1" mode="$2" interface="${3:-}" server_ip="${4:-}"
    local temporary
    temporary=$(mktemp "$DHCP_RUNTIME_DIR/.docker-dhcp-runtime.XXXXXXXX")
    {
        printf 'DHCP_RUNTIME_ENABLED=%s\n' "$enabled"
        printf 'DHCP_RUNTIME_MODE=%s\n' "$mode"
        printf 'DHCP_RUNTIME_INTERFACE=%s\n' "$interface"
        printf 'DHCP_RUNTIME_SERVER_IP=%s\n' "$server_ip"
    } > "$temporary"
    chown root:root "$temporary"
    chmod 644 "$temporary"
    mv -f "$temporary" "$DHCP_RUNTIME_STATE"
}

_configure_dhcp_runtime() {
    local interface="${DHCP_INTERFACE:-}" server_ip="${PROVISION_SERVER_IP:-}"

    case "$NFA_DHCP_MODE" in
        disabled)
            _write_dhcp_runtime_state false disabled
            DHCP_AUTOSTART=false
            export DHCP_AUTOSTART
            echo "  DHCP: disabled in Docker bridge/monitoring mode"
            echo "        Use docker-compose.provisioning.yml on a Linux host for DHCP/ONIE."
            ;;
        host)
            if [ "$(uname -s)" != "Linux" ]; then
                echo "ERROR: Docker DHCP host mode is supported only on Linux" >&2
                return 1
            fi
            if [ -z "$interface" ] || [ -z "$server_ip" ]; then
                echo "ERROR: DHCP_INTERFACE and PROVISION_SERVER_IP are required in Docker DHCP host mode" >&2
                return 1
            fi
            case "$interface" in
                *[!A-Za-z0-9_.:@-]*|lo)
                    echo "ERROR: invalid or unsafe DHCP_INTERFACE: $interface" >&2
                    return 1
                    ;;
            esac
            if ! _valid_ipv4 "$server_ip"; then
                echo "ERROR: invalid PROVISION_SERVER_IP: $server_ip" >&2
                return 1
            fi
            if ! ip link show dev "$interface" >/dev/null 2>&1; then
                echo "ERROR: DHCP_INTERFACE does not exist in the host network namespace: $interface" >&2
                return 1
            fi
            if ! ip -o -4 addr show dev "$interface" 2>/dev/null | \
                    awk '{sub(/\/.*/, "", $4); print $4}' | grep -Fqx -- "$server_ip"; then
                echo "ERROR: PROVISION_SERVER_IP $server_ip is not assigned to $interface" >&2
                return 1
            fi
            if [ "$DHCP_DESIRED_STATE" = "running" ]; then
                DHCP_AUTOSTART=true
            else
                DHCP_AUTOSTART=false
            fi
            export DHCP_AUTOSTART
            _write_dhcp_runtime_state true host "$interface" "$server_ip"
            _set_isc_dhcp_interfaces "$interface"
            echo "✓ Docker DHCP host mode: $server_ip on $interface"
            ;;
        *)
            echo "ERROR: NFA_DHCP_MODE must be 'disabled' or 'host'" >&2
            return 1
            ;;
    esac
}

# Guard every NFA-controlled Docker start without replacing the distro
# executable. Keeping dhcpd at its packaged path preserves path-based AppArmor
# attachment and the native `dhcpd` process name used by pgrep/pkill.
_is_legacy_nfa_dhcp_guard() {
    local candidate="$1"
    [ -f "$candidate" ] && [ ! -L "$candidate" ] || return 1
    grep -Fqx '#!/bin/bash' "$candidate" 2>/dev/null &&
        grep -Fqx '# NFA Docker DHCP runtime guard. Generated by docker-entrypoint.sh.' \
            "$candidate" 2>/dev/null &&
        grep -Fqx 'REAL_DHCPD=/usr/libexec/nfa-dhcpd/dhcpd' \
            "$candidate" 2>/dev/null &&
        grep -Fqx 'exec -a dhcpd "$REAL_DHCPD" "$@"' \
            "$candidate" 2>/dev/null
}

_is_regular_executable() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ -x "$1" ]
}

_is_elf_executable() {
    _is_regular_executable "$1" &&
        [ "$(od -An -t x1 -N 4 "$1" 2>/dev/null | tr -d '[:space:]')" = "7f454c46" ]
}

_render_dhcp_start_guard() {
    local output="$1"
    local real_dhcpd="${2:-/usr/sbin/dhcpd}"
    local runtime_state="${3:-/run/nfa/docker-dhcp-runtime.env}"
    local default_config="${4:-/etc/dhcp/dhcpd.conf}"
    local provisioning_hosts="${5:-/etc/dhcp/dhcpd.hosts}"
    local runtime_config="${6:-/etc/dhcp/.nfa-runtime.conf}"
    local runtime_hosts="${7:-/etc/dhcp/.nfa-runtime.hosts}"
    local runtime_owner_uid="${8:-0}"
    local runtime_owner_gid="${9:-0}"
    # Provision caps inventory at 10,000 bounded records; 8 MiB leaves ample
    # room for their rendered reservations while bounding root-side reads.
    local max_input_bytes="${10:-8388608}"

    {
        printf '%s\n' '#!/bin/bash'
        printf '%s\n' '# NFA Docker DHCP start guard. Generated by docker-entrypoint.sh.'
        printf '%s\n' 'set -u'
        printf 'REAL_DHCPD=%q\n' "$real_dhcpd"
        printf 'RUNTIME_STATE=%q\n' "$runtime_state"
        printf 'DEFAULT_CONFIG=%q\n' "$default_config"
        printf 'PROVISIONING_HOSTS=%q\n' "$provisioning_hosts"
        printf 'RUNTIME_CONFIG=%q\n' "$runtime_config"
        printf 'RUNTIME_HOSTS=%q\n' "$runtime_hosts"
        printf 'RUNTIME_OWNER_UID=%q\n' "$runtime_owner_uid"
        printf 'RUNTIME_OWNER_GID=%q\n' "$runtime_owner_gid"
        printf 'MAX_INPUT_BYTES=%q\n' "$max_input_bytes"
        cat <<'GUARD'

if [ ! -f "$REAL_DHCPD" ] || [ ! -x "$REAL_DHCPD" ]; then
    echo "NFA: isc-dhcp-server binary is missing or not executable: $REAL_DHCPD" >&2
    exit 78
fi

validate_only=false
config="$DEFAULT_CONFIG"
config_count=0
expect_config=false
final_arguments=()
for argument in "$@"; do
    if [ "$expect_config" = "true" ]; then
        config="$argument"
        final_arguments+=("$RUNTIME_CONFIG")
        expect_config=false
        continue
    fi
    case "$argument" in
        --nfa-validate-only)
            if [ "$validate_only" = "true" ]; then
                echo "NFA: duplicate guard validation flag." >&2
                exit 78
            fi
            validate_only=true
            ;;
        -cf)
            config_count=$((config_count + 1))
            final_arguments+=("$argument")
            expect_config=true
            ;;
        *)
            final_arguments+=("$argument")
            ;;
    esac
done
if [ "$expect_config" = "true" ]; then
    echo "NFA: -cf requires a configuration path." >&2
    exit 78
fi
if [ "$config_count" -gt 1 ]; then
    echo "NFA: multiple -cf options are not allowed." >&2
    exit 78
fi
if [ "$config_count" -eq 0 ]; then
    if [ "${#final_arguments[@]}" -eq 0 ]; then
        final_arguments=("-cf" "$RUNTIME_CONFIG")
    else
        final_arguments=("-cf" "$RUNTIME_CONFIG" "${final_arguments[@]}")
    fi
fi

_stage_runtime_snapshot() {
    # This shell/Python process is still outside dhcpd's path-based AppArmor
    # profile, so it can follow the persistent source links. The confined child
    # below receives only atomically published files in /etc/dhcp.
    python3 - "$config" "$PROVISIONING_HOSTS" "$RUNTIME_CONFIG" \
        "$RUNTIME_HOSTS" "$MAX_INPUT_BYTES" "$RUNTIME_OWNER_UID" \
        "$RUNTIME_OWNER_GID" <<'PYTHON_RUNTIME_SNAPSHOT'
import os
import re
import stat
import sys
import tempfile


class SnapshotError(Exception):
    pass


source_config = sys.argv[1]
source_hosts = sys.argv[2]
runtime_config = sys.argv[3]
runtime_hosts = sys.argv[4]
try:
    max_input_bytes = int(sys.argv[5])
    owner_uid = int(sys.argv[6])
    owner_gid = int(sys.argv[7])
except ValueError as exc:
    raise SystemExit("NFA: invalid DHCP runtime snapshot settings") from exc


def read_bounded(path, label):
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError as exc:
        raise SnapshotError(f"{label} is unavailable") from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise SnapshotError(f"{label} is not a regular file")
        if metadata.st_size > max_input_bytes:
            raise SnapshotError(f"{label} is too large")
        chunks = []
        total = 0
        while True:
            chunk = os.read(
                descriptor, min(65536, max_input_bytes - total + 1)
            )
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_input_bytes:
                raise SnapshotError(f"{label} is too large")
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def check_runtime_target(target):
    try:
        metadata = os.lstat(target)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SnapshotError("unsafe runtime target") from exc
    if not stat.S_ISREG(metadata.st_mode):
        raise SnapshotError("unsafe runtime target")


def stage_file(target, content, parent):
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{os.path.basename(target)}.", dir=parent
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fchown(handle.fileno(), owner_uid, owner_gid)
            os.fchmod(handle.fileno(), 0o644)
            os.fsync(handle.fileno())
        return temporary
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


temporaries = {}
try:
    if max_input_bytes <= 0 or owner_uid < 0 or owner_gid < 0:
        raise SnapshotError("invalid runtime snapshot settings")
    for path in (source_config, source_hosts, runtime_config, runtime_hosts):
        if not os.path.isabs(path):
            raise SnapshotError("snapshot paths must be absolute")
    if any(character in source_hosts for character in ('"', "\r", "\n")):
        raise SnapshotError("managed hosts path is invalid")

    runtime_parent = os.path.dirname(runtime_config)
    if runtime_parent != os.path.dirname(runtime_hosts):
        raise SnapshotError("runtime targets must share one directory")
    try:
        parent_metadata = os.lstat(runtime_parent)
    except OSError as exc:
        raise SnapshotError("runtime directory is unavailable") from exc
    if not stat.S_ISDIR(parent_metadata.st_mode):
        raise SnapshotError("unsafe runtime directory")

    config_content = read_bounded(source_config, "source config")
    hosts_content = read_bounded(source_hosts, "source hosts")
    source_hosts_bytes = os.fsencode(source_hosts)
    runtime_hosts_bytes = os.fsencode(runtime_hosts)
    include_pattern = re.compile(
        rb'(?m)(^[ \t]*include[ \t]+")'
        + re.escape(source_hosts_bytes)
        + rb'("[ \t]*;)'
    )
    runtime_content, include_count = include_pattern.subn(
        lambda match: match.group(1) + runtime_hosts_bytes + match.group(2),
        config_content,
    )
    if include_count != 1:
        raise SnapshotError(
            f"managed hosts include count is {include_count}, expected 1"
        )

    for target in (runtime_hosts, runtime_config):
        check_runtime_target(target)
    temporaries[runtime_hosts] = stage_file(
        runtime_hosts, hosts_content, runtime_parent
    )
    temporaries[runtime_config] = stage_file(
        runtime_config, runtime_content, runtime_parent
    )

    for target in (runtime_hosts, runtime_config):
        check_runtime_target(target)
    for target in (runtime_hosts, runtime_config):
        temporary = temporaries[target]
        os.replace(temporary, target)
        temporaries[target] = None

    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    directory_flags |= getattr(os, "O_CLOEXEC", 0)
    directory_flags |= getattr(os, "O_NOFOLLOW", 0)
    directory_descriptor = os.open(runtime_parent, directory_flags)
    try:
        os.fsync(directory_descriptor)
    finally:
        os.close(directory_descriptor)

    for target in (runtime_hosts, runtime_config):
        metadata = os.lstat(target)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != 0o644
            or metadata.st_uid != owner_uid
            or metadata.st_gid != owner_gid
        ):
            raise SnapshotError("runtime snapshot metadata mismatch")
except SnapshotError as exc:
    print(f"NFA: DHCP runtime snapshot failed: {exc}", file=sys.stderr)
    raise SystemExit(1)
except OSError:
    print("NFA: DHCP runtime snapshot failed: I/O error", file=sys.stderr)
    raise SystemExit(1)
finally:
    for temporary in temporaries.values():
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
PYTHON_RUNTIME_SNAPSHOT
}

if [ "$validate_only" = "true" ]; then
    if ! _stage_runtime_snapshot; then
        exit 78
    fi
    if ! "$REAL_DHCPD" -t -cf "$RUNTIME_CONFIG" >/dev/null 2>&1; then
        echo "NFA: invalid DHCP configuration." >&2
        exit 78
    fi
    exit 0
fi

DHCP_RUNTIME_ENABLED=false
DHCP_RUNTIME_MODE=disabled
DHCP_RUNTIME_INTERFACE=
DHCP_RUNTIME_SERVER_IP=
if [ -r "$RUNTIME_STATE" ]; then
    # The file and its parent are root-owned and are not writable by CGI users.
    # shellcheck disable=SC1090
    . "$RUNTIME_STATE"
fi
if [ "$DHCP_RUNTIME_ENABLED" != "true" ] || [ "$DHCP_RUNTIME_MODE" != "host" ]; then
    echo "NFA: DHCP is disabled in Docker bridge/monitoring mode." >&2
    echo "Use docker-compose.provisioning.yml with DHCP_INTERFACE and PROVISION_SERVER_IP." >&2
    exit 78
fi

if [ -z "$DHCP_RUNTIME_INTERFACE" ] || [ -z "$DHCP_RUNTIME_SERVER_IP" ]; then
    echo "NFA: DHCP provisioning server state is incomplete." >&2
    exit 78
fi
if [ "${#final_arguments[@]}" -eq 0 ]; then
    last_argument=
else
    last_argument="${final_arguments[${#final_arguments[@]} - 1]}"
fi
if [ "$last_argument" != "$DHCP_RUNTIME_INTERFACE" ]; then
    echo "NFA: refusing DHCP start on '$last_argument'; expected '$DHCP_RUNTIME_INTERFACE'." >&2
    exit 78
fi
if ! ip -o -4 addr show dev "$DHCP_RUNTIME_INTERFACE" 2>/dev/null | \
        awk '{sub(/\/.*/, "", $4); print $4}' | grep -Fqx -- "$DHCP_RUNTIME_SERVER_IP"; then
    echo "NFA: provisioning IP $DHCP_RUNTIME_SERVER_IP is no longer assigned to $DHCP_RUNTIME_INTERFACE." >&2
    exit 78
fi

if ! _stage_runtime_snapshot; then
    exit 78
fi
if ! "$REAL_DHCPD" -t -cf "$RUNTIME_CONFIG" >/dev/null 2>&1; then
    echo "NFA: refusing to start with an invalid DHCP configuration." >&2
    exit 78
fi
# Both files may contain global, subnet, group or per-host overrides. Validate
# every active directive across free-form/multiline ISC syntax.
if ! python3 - "$RUNTIME_CONFIG" "$RUNTIME_HOSTS" \
    "$DHCP_RUNTIME_SERVER_IP" <<'PYTHON'
import ipaddress
import pathlib
import re
import socket
import sys
from urllib.parse import urlsplit

paths = [pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])]
expected = str(ipaddress.IPv4Address(sys.argv[3]))
directive = re.compile(
    r'(?<![A-Za-z0-9_-])option\s+'
    r'(www-server|default-url|cumulus-provision-url)\s+'
    r'("[^"\r\n]*"|\'[^\'\r\n]*\'|[^\s;]+)\s*;',
    re.IGNORECASE,
)

def without_comments(text):
    output = list(text)
    quoted = [False] * len(text)
    quote = None
    escaped = False
    in_comment = False
    for index, character in enumerate(text):
        if in_comment:
            if character in '\r\n':
                in_comment = False
            else:
                output[index] = ' '
            continue
        if quote is not None:
            quoted[index] = True
            if escaped:
                escaped = False
            elif character == '\\':
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in "\"'":
            quote = character
            quoted[index] = True
        elif character == '#':
            output[index] = ' '
            in_comment = True
    return ''.join(output), quoted

def url_addresses(value):
    parsed = urlsplit(value)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('invalid URL')
    try:
        return {str(ipaddress.IPv4Address(parsed.hostname))}
    except ValueError:
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        return {
            item[4][0]
            for item in socket.getaddrinfo(
                parsed.hostname, port, socket.AF_INET, socket.SOCK_STREAM,
            )
        }

try:
    # A pool provisions only while its ZTP URL is set, so a config where every
    # pool has it empty carries none of these options and is still valid. Every
    # option that IS present must point at this server.
    for path in paths:
        # dhcpd takes a comment in any encoding.
        text = path.read_text(encoding='utf-8', errors='replace')
        searchable, quoted = without_comments(text)
        for match in directive.finditer(searchable):
            if quoted[match.start()]:
                continue
            name = match.group(1).lower()
            value_start, value_end = match.span(2)
            value = text[value_start:value_end].strip()
            number = text.count('\n', 0, match.start()) + 1
            location = f'{path.name}:{number}'
            if name == 'www-server':
                if str(ipaddress.IPv4Address(value)) != expected:
                    raise ValueError(f'{location}: www-server is {value}')
            else:
                if len(value) < 2 or value[0] not in "\"'" or value[-1] != value[0]:
                    raise ValueError(f'{location}: malformed {name}')
                if expected not in url_addresses(value[1:-1]):
                    raise ValueError(f'{location}: {name} targets another server')
except (OSError, ValueError) as exc:
    print(f'NFA: invalid DHCP provisioning override: {exc}', file=sys.stderr)
    raise SystemExit(1)
PYTHON
then
    exit 78
fi

exec "$REAL_DHCPD" "${final_arguments[@]}"
GUARD
    } > "$output"
}

_install_dhcp_start_guard() {
    local system_dhcpd="${1:-/usr/sbin/dhcpd}"
    local guard_path="${2:-/usr/local/libexec/nfa-dhcpd-guard}"
    local legacy_real_dhcpd="${3:-/usr/libexec/nfa-dhcpd/dhcpd}"
    local runtime_state="${4:-/run/nfa/docker-dhcp-runtime.env}"
    local default_config="${5:-/etc/dhcp/dhcpd.conf}"
    local provisioning_hosts="${6:-/etc/dhcp/dhcpd.hosts}"
    local system_directory helper_directory staged_restore staged_guard

    system_directory=$(dirname "$system_dhcpd")
    if _is_legacy_nfa_dhcp_guard "$system_dhcpd"; then
        if ! _is_elf_executable "$legacy_real_dhcpd"; then
            echo "ERROR: legacy NFA dhcpd wrapper found, but its original ELF is not a regular executable: $legacy_real_dhcpd" >&2
            return 1
        fi
        staged_restore=$(mktemp "$system_directory/.dhcpd.restore.XXXXXXXX") || {
            echo "ERROR: could not stage legacy dhcpd restoration" >&2
            return 1
        }
        if ! cp -p "$legacy_real_dhcpd" "$staged_restore" ||
           ! chown root:root "$staged_restore" ||
           ! chmod 0755 "$staged_restore" ||
           ! _is_elf_executable "$staged_restore" ||
           ! sync -f "$staged_restore"; then
            rm -f "$staged_restore"
            echo "ERROR: legacy NFA dhcpd restoration could not be prepared; wrapper retained" >&2
            return 1
        fi
        if ! mv -f "$staged_restore" "$system_dhcpd"; then
            rm -f "$staged_restore"
            echo "ERROR: legacy NFA dhcpd wrapper could not be replaced atomically" >&2
            return 1
        fi
        sync -f "$system_directory"
        if ! _is_elf_executable "$system_dhcpd"; then
            echo "ERROR: restored isc-dhcp-server binary is invalid" >&2
            return 1
        fi
        echo "✓ Restored distro dhcpd path from legacy NFA Docker layout"
    elif [ -f "$system_dhcpd" ] &&
         [ "$(head -c 2 "$system_dhcpd" 2>/dev/null || true)" = "#!" ]; then
        echo "ERROR: refusing to replace unknown wrapper at $system_dhcpd" >&2
        return 1
    elif ! _is_elf_executable "$system_dhcpd"; then
        echo "ERROR: isc-dhcp-server binary is missing or not a regular ELF executable: $system_dhcpd" >&2
        return 1
    fi

    helper_directory=$(dirname "$guard_path")
    if [ -L "$helper_directory" ] ||
       { [ -e "$helper_directory" ] && [ ! -d "$helper_directory" ]; }; then
        echo "ERROR: unsafe DHCP start-guard directory: $helper_directory" >&2
        return 1
    fi
    mkdir -p "$helper_directory"
    chown root:root "$helper_directory"
    chmod 0755 "$helper_directory"
    staged_guard=$(mktemp "$helper_directory/.nfa-dhcpd-guard.XXXXXXXX") || {
        echo "ERROR: could not stage Docker DHCP start guard" >&2
        return 1
    }
    if ! _render_dhcp_start_guard "$staged_guard" "$system_dhcpd" \
            "$runtime_state" "$default_config" "$provisioning_hosts" ||
       ! chown root:root "$staged_guard" ||
       ! chmod 0755 "$staged_guard" ||
       ! _is_regular_executable "$staged_guard" ||
       ! sync -f "$staged_guard"; then
        rm -f "$staged_guard"
        echo "ERROR: Docker DHCP start guard could not be installed" >&2
        return 1
    fi
    if ! mv -f "$staged_guard" "$guard_path"; then
        rm -f "$staged_guard"
        echo "ERROR: Docker DHCP start guard could not be activated" >&2
        return 1
    fi
    sync -f "$helper_directory"
}

_configure_dhcp_runtime
_install_dhcp_start_guard

if _docker_dhcp_is_managed; then
    DHCP_MANAGED_REFERENCES_OK=true
    if [ "$NFA_DHCP_MODE" = "host" ] && \
       ! _migrate_managed_dhcp_server_references "$PROVISION_SERVER_IP"; then
        DHCP_MANAGED_REFERENCES_OK=false
        DHCP_AUTOSTART=false
        echo "⚠ DHCP will stay stopped until its managed configuration is repaired" >&2
    fi
    if ! /usr/local/libexec/nfa-dhcpd-guard --nfa-validate-only \
        -cf /etc/dhcp/dhcpd.conf >/dev/null 2>&1; then
        echo "⚠ Existing NFA-managed DHCP config is invalid; DHCP will stay disabled until it is repaired" >&2
        DHCP_AUTOSTART=false
    elif [ "$DHCP_MANAGED_REFERENCES_OK" = "true" ]; then
        echo "✓ Existing NFA DHCP config validated"
    else
        echo "⚠ DHCP syntax is valid, but its provisioning server references are not ready" >&2
    fi
elif _docker_dhcp_is_packaged_sample && [ "$NFA_DHCP_MODE" = "host" ]; then
    DHCP_AUTOSTART=false
    echo "  DHCP: packaged sample retained; service will stay stopped"
    echo "        Save a validated network-specific config from Provision before starting DHCP."
elif _docker_dhcp_is_packaged_sample; then
    echo "  DHCP config: packaged sample retained (monitoring mode)"
elif [ "${NFA_REPLACE_DHCP_CONFIG:-false}" = "true" ]; then
    if [ "$NFA_DHCP_MODE" != "host" ]; then
        echo "ERROR: NFA_REPLACE_DHCP_CONFIG requires Docker DHCP host mode" >&2
        exit 1
    fi
    _install_docker_dhcp_config "$PROVISION_SERVER_IP" true
    echo "✓ Foreign DHCP config explicitly replaced after validation + backup"
else
    echo "⚠ Existing non-NFA DHCP config preserved. Set NFA_REPLACE_DHCP_CONFIG=true to replace it explicitly."
fi

# Write a legacy default only outside explicit provisioning mode. The runtime
# guard still blocks any actual bridge-mode start.
if [ "$NFA_DHCP_MODE" != "host" ] && [ -z "$(_read_isc_dhcp_interface)" ]; then
    _set_isc_dhcp_interfaces eth0
fi

# ZTP script in web root (writable by nfa)
if [ ! -f /var/www/html/cumulus-ztp.sh ]; then
    echo '#!/bin/bash' > /var/www/html/cumulus-ztp.sh
    echo '# CUMULUS-AUTOPROVISIONING' >> /var/www/html/cumulus-ztp.sh
    echo '# Edit this script from the Provision page' >> /var/www/html/cumulus-ztp.sh
fi
chown nfa:www-data /var/www/html/cumulus-ztp.sh
chmod 775 /var/www/html/cumulus-ztp.sh

# Base config files permissions
if [ -d /home/nfa/nfa/sw-base ]; then
    chown -R nfa:nfa /home/nfa/nfa/sw-base
    chmod 755 /home/nfa/nfa/sw-base
    find /home/nfa/nfa/sw-base -type f -exec chmod 644 {} +
    # Binaries and scripts need execute
    for f in exa cmd nvc nvt motd.sh; do
        [ -f "/home/nfa/nfa/sw-base/$f" ] && chmod 755 "/home/nfa/nfa/sw-base/$f"
    done
    echo "✓ sw-base files ready ($(ls /home/nfa/nfa/sw-base/ 2>/dev/null | wc -l) files)"
fi

# DHCP server: start only when the persistent desired state is running and a
# network-specific config passed validation. DHCP_AUTOSTART seeds that state on
# the first container run; subsequent UI Start/Stop choices take precedence.
if [ "${DHCP_AUTOSTART:-false}" = "true" ] && [ -f /etc/dhcp/dhcpd.conf ]; then
    if ! /usr/local/libexec/nfa-dhcpd-guard --nfa-validate-only \
        -cf /etc/dhcp/dhcpd.conf >/dev/null 2>&1; then
        echo "  DHCP: not started because dhcpd.conf failed validation" >&2
        DHCP_AUTOSTART=false
    fi
fi
mkdir -p /var/log/nfa
touch /var/log/nfa/dhcpd.log
chown www-data:www-data /var/log/nfa/dhcpd.log
chmod 664 /var/log/nfa/dhcpd.log
if [ "${DHCP_AUTOSTART:-false}" = "true" ] && [ -f /etc/dhcp/dhcpd.conf ]; then
    DHCP_IFACE=$(_read_isc_dhcp_interface)
    DHCP_IFACE="${DHCP_IFACE:-eth0}"
    mkdir -p /var/log/nfa 2>/dev/null
    # -d keeps dhcpd in the foreground logging to stderr; redirect to a file so the logs
    # survive (no syslog/journald in the container) and the Provision UI can tail them.
    /usr/local/libexec/nfa-dhcpd-guard -d -cf /etc/dhcp/dhcpd.conf "$DHCP_IFACE" >> /var/log/nfa/dhcpd.log 2>&1 &
    sleep 1
    if pgrep -x dhcpd >/dev/null 2>&1; then
        echo "✓ DHCP server started (interface: $DHCP_IFACE, log: /var/log/nfa/dhcpd.log)"
    else
        echo "  DHCP: not started (see /var/log/nfa/dhcpd.log)"
    fi
else
    echo "  DHCP: not started (start from Provision page or set DHCP_AUTOSTART=true)"
fi

# ─── SSH Server Setup ───
# Only NFA_SSHD=yes starts an SSH service on TCP/2033 and gives the nfa account
# its password, which everybody knows. `docker exec` gives a shell without it.
SSHD_ENABLED=false
case "$(printf '%s' "${NFA_SSHD:-no}" | tr '[:upper:]' '[:lower:]')" in
    yes|true|on|1) SSHD_ENABLED=true ;;
    no|false|off|0) ;;
    *)
        echo "⚠ NFA_SSHD=$NFA_SSHD is not understood (use yes or no); the SSH service stays off" >&2
        ;;
esac
if [ "$SSHD_ENABLED" = true ]; then
    echo "nfa:nfa" | chpasswd 2>/dev/null
else
    # The image ships the account without a password. Lock it all the same: a
    # writable layer that went through an SSH-enabled start holds the known one.
    passwd -l nfa >/dev/null 2>&1 ||
        echo "⚠ the password of the nfa account could not be locked" >&2
fi

# ─── Start Services ───
echo ""
echo "Starting services..."

# Start cron
service cron start > /dev/null 2>&1
echo "  ✓ cron"

# Start fcgiwrap (CGI scripts for web API). A Docker restart reuses the
# container writable layer, so the socket pathname can outlive the old process.
# Remove only that stale runtime artifact and do not report readiness until the
# replacement process is alive and has created a real Unix socket.
# Bound CGI concurrency independently of device SSH parallelism. A live table
# query must not occupy the only worker used by auth, status and admin pages.
NFA_FCGI_WORKERS="${NFA_FCGI_WORKERS:-12}"
case "$NFA_FCGI_WORKERS" in
    ''|*[!0-9]*|0|0*)
        echo "ERROR: NFA_FCGI_WORKERS must be an integer from 1 to 32" >&2
        exit 1 ;;
esac
if [ "${#NFA_FCGI_WORKERS}" -gt 2 ] || [ "$NFA_FCGI_WORKERS" -gt 32 ]; then
    echo "ERROR: NFA_FCGI_WORKERS must be an integer from 1 to 32" >&2
    exit 1
fi
FCGIWRAP_SOCKET=/var/run/fcgiwrap.socket
FCGIWRAP_PID=""

_fcgiwrap_pool_healthy() {
    local snapshot
    [ -n "$FCGIWRAP_PID" ] && [ -S "$FCGIWRAP_SOCKET" ] || return 1
    snapshot=$(ps -eo pid=,ppid=,pgid=,stat=,comm=) || return 1
    # -c 1 serves directly in the leader. Larger pools fork exactly N workers;
    # fcgiwrap does not replace workers that die, and orphan workers can keep
    # accepting requests after the master dies. Neither case is a healthy pool.
    awk -v master="$FCGIWRAP_PID" -v expected="$NFA_FCGI_WORKERS" '
        $3 == master && $4 !~ /^[ZX]/ && $5 ~ /(^|\/)fcgiwrap$/ {
            if ($1 == master) leader = 1
            if ($2 == master) workers++
        }
        END { exit !(leader && (expected == 1 || workers == expected)) }
    ' <<< "$snapshot"
}

_fcgiwrap_group_alive() {
    local snapshot
    [ -n "$FCGIWRAP_PID" ] || return 1
    # Exclude zombies, including an initial master reparented to nginx PID 1.
    # If process inspection fails, keep treating the group as alive rather
    # than launch an overlapping replacement that cannot be owned safely.
    snapshot=$(ps -eo pgid=,stat=) || return 0
    awk -v group="$FCGIWRAP_PID" '
        $1 == group && $2 !~ /^[ZX]/ { alive = 1 }
        END { exit !alive }
    ' <<< "$snapshot"
}

_stop_fcgiwrap() {
    local attempt
    [ -n "$FCGIWRAP_PID" ] || return 0
    # Each launch owns a separate session/process group. Never pkill by name:
    # doing so can kill unrelated pools and cannot distinguish orphan workers.
    kill -TERM -- "-$FCGIWRAP_PID" 2>/dev/null || true
    for attempt in {1..20}; do
        _fcgiwrap_group_alive || break
        sleep 0.1
    done
    if _fcgiwrap_group_alive; then
        kill -KILL -- "-$FCGIWRAP_PID" 2>/dev/null || true
        for attempt in {1..20}; do
            _fcgiwrap_group_alive || break
            sleep 0.1
        done
    fi
    if _fcgiwrap_group_alive; then
        echo "ERROR: fcgiwrap pool $FCGIWRAP_PID could not be stopped" >&2
        return 1
    fi
    wait "$FCGIWRAP_PID" 2>/dev/null || true
    FCGIWRAP_PID=""
    return 0
}

_start_fcgiwrap() {
    local attempt
    # Refuse to overwrite ownership of a pool that has not been cleaned up.
    [ -z "$FCGIWRAP_PID" ] || return 1
    rm -f -- "$FCGIWRAP_SOCKET"
    setsid /usr/sbin/fcgiwrap -f -c "$NFA_FCGI_WORKERS" -s "unix:$FCGIWRAP_SOCKET" &
    FCGIWRAP_PID=$!
    for attempt in {1..50}; do
        if _fcgiwrap_pool_healthy; then
            if chown www-data:www-data "$FCGIWRAP_SOCKET" &&
               chmod 660 "$FCGIWRAP_SOCKET" && _fcgiwrap_pool_healthy; then
                return 0
            fi
            break
        fi
        kill -0 "$FCGIWRAP_PID" 2>/dev/null || break
        sleep 0.1
    done
    _stop_fcgiwrap || return 1
    rm -f -- "$FCGIWRAP_SOCKET"
    echo "ERROR: fcgiwrap did not create a complete live pool within 5 seconds" >&2
    return 1
}

if ! _start_fcgiwrap; then
    exit 1
fi
echo "  ✓ fcgiwrap ($NFA_FCGI_WORKERS workers)"

# Start SSH server (port 2033)
if [ "$SSHD_ENABLED" = true ]; then
    /usr/sbin/sshd 2>/dev/null && echo "  ✓ sshd (port 2033)" || echo "  ⚠ sshd failed to start"
else
    echo "  sshd: not started (only with NFA_SSHD=yes)"
fi

# Console bridge lifecycle helpers. The supervisor owns and reaps each bridge
# process, then restarts it if it exits while nginx keeps the container alive.
CONSOLE_LOG_FILE=/var/log/nfa/console.log
CONSOLE_RESTART_DELAY=1
CONSOLE_READY_DELAY=0.2

# Serve upgrade images over IPv6 when the container has IPv6 networking.
# Match the native installer fallback so IPv4-only kernels still start nginx.
if [ ! -r /proc/net/if_inet6 ]; then
    echo "  IPv6 not available — removing [::] listen directives from nginx config"
    sed -i '/listen \[::]/d' /etc/nginx/sites-available/nfa
fi

# Switch platforms already serve their own REST API on 8765, so a container
# sharing the host network cannot take that port. console-pty reads this
# variable itself; the readiness probes and the nginx route have to follow it.
CONSOLE_PTY_PORT="${CONSOLE_PTY_PORT:-8765}"
case "$CONSOLE_PTY_PORT" in
    ''|*[!0-9]*)
        echo "ERROR: CONSOLE_PTY_PORT must be a port number: '$CONSOLE_PTY_PORT'" >&2
        exit 1
        ;;
esac
if [ "$CONSOLE_PTY_PORT" -lt 1 ] || [ "$CONSOLE_PTY_PORT" -gt 65535 ]; then
    echo "ERROR: CONSOLE_PTY_PORT is out of range: $CONSOLE_PTY_PORT" >&2
    exit 1
fi
export CONSOLE_PTY_PORT
# Keep the web route pointing at the bridge wherever it was moved to. Rewriting
# from whatever the file currently holds keeps a restart with a new value correct.
if ! sed -i -E \
    "s|(proxy_pass http://127\.0\.0\.1:)[0-9]+(;)|\1${CONSOLE_PTY_PORT}\2|" \
    /etc/nginx/sites-available/nfa; then
    echo "ERROR: could not point the console route at port $CONSOLE_PTY_PORT" >&2
    exit 1
fi

_stop_console_bridge() {
    if [ -n "${console_bridge_pid:-}" ]; then
        kill "$console_bridge_pid" 2>/dev/null || true
        wait "$console_bridge_pid" 2>/dev/null || true
    fi
}

_supervise_console_bridge() {
    local console_bridge_pid console_status
    trap _stop_console_bridge EXIT
    trap 'exit 0' TERM INT

    while true; do
        runuser -u www-data -- python3 /home/nfa/nfa/console-pty.py \
            >> "$CONSOLE_LOG_FILE" 2>&1 &
        console_bridge_pid=$!
        if wait "$console_bridge_pid"; then
            console_status=0
        else
            console_status=$?
        fi
        console_bridge_pid=""
        echo "  ⚠ console-pty exited (status $console_status); restarting in ${CONSOLE_RESTART_DELAY}s" >&2
        sleep "$CONSOLE_RESTART_DELAY"
    done
}

_console_port_ready() {
    (exec 3<>"/dev/tcp/127.0.0.1/$CONSOLE_PTY_PORT") 2>/dev/null
}

_console_service_ready() {
    local response status body
    response=$(curl --silent --show-error --max-time 1 \
        --write-out $'\n%{http_code}' \
        "http://127.0.0.1:${CONSOLE_PTY_PORT}/" 2>/dev/null) || return 1
    status=${response##*$'\n'}
    body=${response%$'\n'*}
    [ "$status" = "400" ] && [ "$body" = "invalid session id" ]
}

_wait_for_console_bridge() {
    local console_attempt
    for console_attempt in {1..50}; do
        if _console_service_ready; then
            return 0
        fi
        if ! kill -0 "$CONSOLE_SUPERVISOR_PID" 2>/dev/null; then
            return 1
        fi
        sleep "$CONSOLE_READY_DELAY"
    done
    return 1
}

# Start the supervised Console bridge (web SSH terminal, admin-gated) as
# www-data. Do not report the application ready until its TCP listener exists.
mkdir -p /var/log/nfa 2>/dev/null && chown www-data:www-data /var/log/nfa 2>/dev/null || true
if _console_port_ready; then
    echo "ERROR: console port 127.0.0.1:${CONSOLE_PTY_PORT} is already owned by another process" >&2
    echo "       Set CONSOLE_PTY_PORT to a free port, for example:" >&2
    echo "       docker run ... -e CONSOLE_PTY_PORT=18765 ..." >&2
    exit 1
fi
_supervise_console_bridge &
CONSOLE_SUPERVISOR_PID=$!
if ! _wait_for_console_bridge; then
    echo "ERROR: console-pty did not become ready on 127.0.0.1:${CONSOLE_PTY_PORT}" >&2
    kill "$CONSOLE_SUPERVISOR_PID" 2>/dev/null || true
    wait "$CONSOLE_SUPERVISOR_PID" 2>/dev/null || true
    exit 1
fi
echo "  ✓ console-pty (127.0.0.1:${CONSOLE_PTY_PORT})"

# Watchdog for the fire-and-forget daemons. The console supervisor above only
# owns console-pty; nginx as PID 1 keeps the container alive even when
# fcgiwrap dies (every CGI API answers 502) or cron dies (all scheduled
# collection silently stops). Inspect the owned CGI pool and cron's exact name
# and restart with the same commands used at startup. A daemon that dies more than
# WATCHDOG_STORM_LIMIT times inside WATCHDOG_STORM_WINDOW seconds is abandoned
# with a CRITICAL log instead of restarting forever; the container stays up.
WATCHDOG_POLL_DELAY=$CONSOLE_RESTART_DELAY
WATCHDOG_STORM_LIMIT=5
WATCHDOG_STORM_WINDOW=60

_restart_fcgiwrap() {
    _stop_fcgiwrap || return 1
    _start_fcgiwrap
}

_restart_cron() {
    service cron start > /dev/null 2>&1
}

_supervise_services() {
    local now
    local fcgiwrap_deaths=0 fcgiwrap_window_start=0 fcgiwrap_abandoned=false
    local cron_deaths=0 cron_window_start=0 cron_abandoned=false
    local vrf_ifindex vrf_ifindex_seen="$MGMT_VRF_IFINDEX"
    trap '_stop_fcgiwrap || true' EXIT
    trap 'exit 0' TERM INT

    while true; do
        sleep "$WATCHDOG_POLL_DELAY"

        if [ "$fcgiwrap_abandoned" != true ] && ! _fcgiwrap_pool_healthy; then
            now=$(date +%s)
            if [ $((now - fcgiwrap_window_start)) -gt "$WATCHDOG_STORM_WINDOW" ]; then
                fcgiwrap_window_start=$now
                fcgiwrap_deaths=0
            fi
            fcgiwrap_deaths=$((fcgiwrap_deaths + 1))
            if [ "$fcgiwrap_deaths" -gt "$WATCHDOG_STORM_LIMIT" ]; then
                fcgiwrap_abandoned=true
                echo "CRITICAL: fcgiwrap pool failed more than ${WATCHDOG_STORM_LIMIT} times in ${WATCHDOG_STORM_WINDOW}s; not restarting it again (container stays up)" >&2
            else
                echo "  ⚠ fcgiwrap pool is incomplete; restarting (${fcgiwrap_deaths}/${WATCHDOG_STORM_LIMIT} within ${WATCHDOG_STORM_WINDOW}s)" >&2
                _restart_fcgiwrap || echo "  ⚠ fcgiwrap pool restart failed; watchdog will retry" >&2
            fi
        fi

        if [ "$cron_abandoned" != true ] && ! pgrep -x cron >/dev/null 2>&1; then
            now=$(date +%s)
            if [ $((now - cron_window_start)) -gt "$WATCHDOG_STORM_WINDOW" ]; then
                cron_window_start=$now
                cron_deaths=0
            fi
            cron_deaths=$((cron_deaths + 1))
            if [ "$cron_deaths" -gt "$WATCHDOG_STORM_LIMIT" ]; then
                cron_abandoned=true
                echo "CRITICAL: cron died more than ${WATCHDOG_STORM_LIMIT} times in ${WATCHDOG_STORM_WINDOW}s; not restarting it again (container stays up)" >&2
            else
                echo "  ⚠ cron died; restarting (${cron_deaths}/${WATCHDOG_STORM_LIMIT} within ${WATCHDOG_STORM_WINDOW}s)" >&2
                _restart_cron || echo "  ⚠ cron restart failed; watchdog will retry" >&2
            fi
        fi

        # Only when the services were started inside the management VRF. A VRF
        # that is deleted and created again is a new device with a new ifindex,
        # while every socket opened so far stays bound to the old one. Nothing
        # is restarted from here: one line per change, the operator decides.
        if [ -n "$MGMT_VRF_IFINDEX" ]; then
            vrf_ifindex=$(cat "$NFA_SYS_CLASS_NET/$NFA_MGMT_VRF/ifindex" 2>/dev/null) || vrf_ifindex=""
            if [ "$vrf_ifindex" != "$vrf_ifindex_seen" ]; then
                vrf_ifindex_seen=$vrf_ifindex
                if [ -z "$vrf_ifindex" ]; then
                    echo "CRITICAL: the $NFA_MGMT_VRF VRF device the services were started in (ifindex $MGMT_VRF_IFINDEX) is gone; the services are still bound to that old device. When the VRF is back, restart the container: docker restart nfa" >&2
                elif [ "$vrf_ifindex" != "$MGMT_VRF_IFINDEX" ]; then
                    echo "CRITICAL: the $NFA_MGMT_VRF VRF was re-created (ifindex $MGMT_VRF_IFINDEX at start, now $vrf_ifindex); the services are still bound to the old device and do not use the new one. Restart the container: docker restart nfa" >&2
                fi
            fi
        fi
    done
}

_supervise_services &

# ─── NetAgent (optional) ───
# NetAgent is installed by Setup into its volume, not shipped in the image.
# Started here so that, on a switch, it runs inside the management VRF like
# the other services. It does nothing until an install enabled it.
if [ -x /usr/local/libexec/nfa-netagent-service ]; then
    /usr/local/libexec/nfa-netagent-service &
fi

# ─── HTTP port (optional) ───
# NFA_HTTP_PORT=<port> moves the plain HTTP listener of nginx from 80 to that
# port: for a container on the host's network, next to a service that already
# holds port 80. Unset, empty or 80: the site file is as the image ships it.
#
# ONIE and ZTP clients fetch from port 80, so another port is refused together
# with NFA_DHCP_MODE=host. A value that is no port, or a port something else
# listens on, stops the start: listening on 80 instead would collide with
# that other service, or leave the UI where nobody looks for it.
HTTP_SITE_FILE=/etc/nginx/sites-available/nfa
# Ends every listen line that is on another port than 80, so that a later
# start finds it again. A restarted container keeps its writable layer.
HTTP_SITE_MARK='# nfa-http'
NFA_HTTP_LISTEN_PORT=80

# Give the plain HTTP listen lines of the site the port $1: the marked lines
# of an earlier start and the packaged port-80 ones.
_http_write_site() {
    local staged
    staged=$(mktemp) || return 1
    if HTTP_PORT="$1" HTTP_MARK="$HTTP_SITE_MARK" \
        awk '
            BEGIN { port = ENVIRON["HTTP_PORT"]; mark = ENVIRON["HTTP_MARK"] }
            {
                line = $0
                was = (length(line) >= length(mark) &&
                       substr(line, length(line) - length(mark) + 1) == mark)
                if (was) {
                    line = substr(line, 1, length(line) - length(mark))
                    sub(/[ \t]+$/, "", line)
                }
                if ((was || line ~ /^[ \t]*listen[ \t]+(\[::\]:)?80([ \t][^;]*)?;[ \t]*$/) &&
                    match(line, /^[ \t]*listen[ \t]+(\[::\]:)?/)) {
                    head = substr(line, 1, RLENGTH)
                    rest = substr(line, RLENGTH + 1)
                    sub(/^[0-9]+/, "", rest)
                    line = head port rest
                    if (port != "80") line = line " " mark
                    changed++
                }
                print line
            }
            END { exit !changed }
        ' "$HTTP_SITE_FILE" > "$staged" && cat "$staged" > "$HTTP_SITE_FILE"; then
        rm -f "$staged"
        return 0
    fi
    rm -f "$staged"
    return 1
}

_setup_http_port() {
    local port="${NFA_HTTP_PORT:-}" listeners
    case "$port" in
        "") port=80 ;;
        *[!0-9]*|0*|??????*) port="" ;;
        *) [ "$port" -le 65535 ] 2>/dev/null || port="" ;;
    esac
    if [ -z "$port" ]; then
        echo "ERROR: NFA_HTTP_PORT must be a TCP port (1-65535): '${NFA_HTTP_PORT:-}'" >&2
        exit 1
    fi
    if [ "$port" != 80 ]; then
        if [ "${NFA_DHCP_MODE:-disabled}" = host ]; then
            echo "ERROR: NFA_HTTP_PORT=$port cannot be used with NFA_DHCP_MODE=host: ONIE and ZTP clients fetch from port 80" >&2
            exit 1
        fi
        # With host networking the host's own listeners are visible as well.
        if ! listeners=$(ss -H -ltn "sport = :$port" 2>/dev/null); then
            echo "ERROR: NFA_HTTP_PORT=$port could not be checked for another listener ('ss' failed)" >&2
            exit 1
        fi
        if [ -n "$listeners" ]; then
            echo "ERROR: NFA_HTTP_PORT=$port is already in use" >&2
            exit 1
        fi
    fi
    # Also back to 80: the lines of an earlier start must not stay behind.
    if [ "$port" != 80 ] || grep -q "$HTTP_SITE_MARK\$" "$HTTP_SITE_FILE" 2>/dev/null; then
        if ! _http_write_site "$port"; then
            echo "ERROR: the HTTP listener could not be moved to port $port in $HTTP_SITE_FILE (no listen line, or the file cannot be written)" >&2
            exit 1
        fi
    fi
    NFA_HTTP_LISTEN_PORT=$port
}
_setup_http_port

# ─── HTTPS (optional) ───
# NFA_HTTPS_PORT=<port> adds a TLS listener on that port to the same nginx
# server block, so every location answers there as well. Plain HTTP on port 80
# (or NFA_HTTP_PORT) stays exactly as it is: ONIE/ZTP clients and the health
# probes use it. Unset
# or empty: no listener, no certificate, and the site file is not touched.
#
# The certificate is the operator's own pair when one is mounted in
# HTTPS_SUPPLIED_DIR (tls.crt and tls.key, PEM), otherwise a self-signed pair
# created once and kept in the system-config volume, where it survives the
# container being re-created.
#
# nginx is the container's main process: a listener it cannot open or a
# certificate it cannot load would stop the container and, with a restart
# policy, loop. Whatever goes wrong here therefore ends in one warning line and
# a container that serves HTTP only.
HTTPS_SITE_FILE=/etc/nginx/sites-available/nfa
HTTPS_SUPPLIED_DIR=/etc/nfa-tls
HTTPS_GENERATED_DIR="$SYSTEM_CONFIG_DIR/tls"
# Ends every line added to the site file. A restarted container keeps its
# writable layer; the lines of the earlier start are found by it.
HTTPS_SITE_MARK='# nfa-https'
# One-line outcome, printed under the ready message.
HTTPS_STATUS=""

# Rewrite the site file without the lines of an earlier start and, when a port
# is given ($1, with certificate $2 and key $3), with a TLS twin of every
# port-80 listen line (IPv4, and IPv6 where the file still has it) followed by
# the certificate. Fails, leaving the file as it was, when there is no port-80
# listen line to follow.
_https_write_site() {
    local staged
    staged=$(mktemp) || return 1
    if HTTPS_PORT="${1:-}" HTTPS_CERT="${2:-}" HTTPS_KEY="${3:-}" HTTPS_MARK="$HTTPS_SITE_MARK" \
        HTTP_PORT="${NFA_HTTP_LISTEN_PORT:-80}" \
        awk '
            BEGIN {
                port = ENVIRON["HTTPS_PORT"]; mark = ENVIRON["HTTPS_MARK"]
                # The plain HTTP listen lines: on 80, or where NFA_HTTP_PORT put them.
                http = ENVIRON["HTTP_PORT"]
                plain = "^[ \t]*listen[ \t]+(\\[::\\]:)?" http "([ \t][^;]*)?;"
            }
            length($0) >= length(mark) &&
                substr($0, length($0) - length(mark) + 1) == mark { next }
            { print }
            port != "" && $0 ~ plain {
                match($0, /^[ \t]*/)
                indent = substr($0, 1, RLENGTH)
                match($0, /^[ \t]*listen[ \t]+/)
                rest = substr($0, RLENGTH + 1)
                address = ""
                if (substr(rest, 1, 5) == "[::]:") { address = "[::]:"; rest = substr(rest, 6) }
                rest = substr(rest, length(http) + 1)
                sub(/;.*/, "", rest)
                print indent "listen " address port " ssl" rest "; " mark
                if (!added++) {
                    print indent "ssl_certificate \"" ENVIRON["HTTPS_CERT"] "\"; " mark
                    print indent "ssl_certificate_key \"" ENVIRON["HTTPS_KEY"] "\"; " mark
                    print indent "ssl_protocols TLSv1.2 TLSv1.3; " mark
                }
            }
            END { exit (port != "" && !added) }
        ' "$HTTPS_SITE_FILE" > "$staged" && cat "$staged" > "$HTTPS_SITE_FILE"; then
        rm -f "$staged"
        return 0
    fi
    rm -f "$staged"
    return 1
}

# $1 certificate, $2 key: an earlier start's pair that is still good for a day.
_https_generated_pair_usable() {
    [ -s "$1" ] && [ -s "$2" ] || return 1
    openssl x509 -in "$1" -noout -checkend 86400 >/dev/null 2>&1
}

# $1 certificate, $2 key. The key is readable by root only, which is who the
# nginx master process reads it as; both files appear only once complete.
_https_generate_pair() {
    local cert="$1" key="$2" directory name
    directory=$(dirname "$cert")
    name=$(hostname 2>/dev/null | tr -cd 'A-Za-z0-9.-' | cut -c1-63) || name=""
    [ -n "$name" ] || name=nfa
    mkdir -p "$directory" && chown root:root "$directory" && chmod 700 "$directory" || return 1
    rm -f "$cert.new" "$key.new"
    if (umask 077 && openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days 825 \
            -subj "/CN=$name" -addext "subjectAltName=DNS:$name" \
            -keyout "$key.new" -out "$cert.new") >/dev/null 2>&1 &&
       [ -s "$cert.new" ] && [ -s "$key.new" ] &&
       chmod 600 "$key.new" && chmod 644 "$cert.new" &&
       mv -f "$key.new" "$key" && mv -f "$cert.new" "$cert"; then
        return 0
    fi
    rm -f "$cert.new" "$key.new"
    return 1
}

# $1 why
_https_not_enabled() {
    HTTPS_STATUS="⚠ HTTPS not enabled (NFA_HTTPS_PORT=$NFA_HTTPS_PORT): $1; the web UI is served over HTTP only"
}

_setup_https() {
    local port="${NFA_HTTPS_PORT:-}" cert key kind listeners report
    # First the lines of an earlier start, so that every return below leaves
    # the site file as the image ships it.
    if grep -q "$HTTPS_SITE_MARK\$" "$HTTPS_SITE_FILE" 2>/dev/null && ! _https_write_site 2>/dev/null; then
        HTTPS_STATUS="⚠ the HTTPS lines of an earlier start could not be removed from $HTTPS_SITE_FILE"
        return 0
    fi
    [ -n "$port" ] || return 0
    case "$port" in
        *[!0-9]*|0*|80|??????*) port="" ;;
        *) [ "$port" -le 65535 ] 2>/dev/null || port="" ;;
    esac
    if [ -z "$port" ]; then
        _https_not_enabled "the value is not a usable TCP port (1-65535, and not 80)"
        return 0
    fi
    if [ "$port" = "${NFA_HTTP_LISTEN_PORT:-80}" ]; then
        _https_not_enabled "TCP port $port is the plain HTTP port (NFA_HTTP_PORT)"
        return 0
    fi
    # Every other listener of this container is up by now, and with host
    # networking the host's own are visible as well.
    if ! listeners=$(ss -H -ltn "sport = :$port" 2>/dev/null); then
        _https_not_enabled "TCP port $port could not be checked for another listener ('ss' failed)"
        return 0
    fi
    if [ -n "$listeners" ]; then
        _https_not_enabled "TCP port $port is already in use"
        return 0
    fi
    cert="$HTTPS_SUPPLIED_DIR/tls.crt"
    key="$HTTPS_SUPPLIED_DIR/tls.key"
    if [ -e "$cert" ] || [ -L "$cert" ] || [ -e "$key" ] || [ -L "$key" ]; then
        # The operator's pair is never replaced by a self-signed one, a link
        # whose target is outside the mount included.
        kind="certificate $cert"
        if [ ! -s "$cert" ] || [ ! -s "$key" ]; then
            _https_not_enabled "$HTTPS_SUPPLIED_DIR must hold both tls.crt and tls.key"
            return 0
        fi
        # nginx would ask for the passphrase on the terminal, where there is one.
        if grep -q 'ENCRYPTED' "$key" 2>/dev/null; then
            _https_not_enabled "$key is protected by a passphrase"
            return 0
        fi
    else
        cert="$HTTPS_GENERATED_DIR/nfa.crt"
        key="$HTTPS_GENERATED_DIR/nfa.key"
        kind="self-signed certificate $cert"
        if ! command -v openssl >/dev/null 2>&1; then
            _https_not_enabled "openssl is not available to create a certificate; mount one in $HTTPS_SUPPLIED_DIR (tls.crt, tls.key)"
            return 0
        fi
        if ! _https_generated_pair_usable "$cert" "$key" &&
           ! _https_generate_pair "$cert" "$key" 2>/dev/null; then
            _https_not_enabled "a self-signed certificate could not be created in $HTTPS_GENERATED_DIR"
            return 0
        fi
    fi
    if ! _https_write_site "$port" "$cert" "$key" 2>/dev/null; then
        _https_not_enabled "the listener could not be added to $HTTPS_SITE_FILE (no port-${NFA_HTTP_LISTEN_PORT:-80} listen line, or the file cannot be written)"
        return 0
    fi
    # nginx loads the certificate and key here exactly as it will at start.
    if ! report=$(nginx -t 2>&1 </dev/null); then
        report=$(printf '%s\n' "$report" | grep -F -m 1 '[emerg]') || report="nginx -t failed"
        _https_write_site 2>/dev/null || true
        _https_not_enabled "nginx does not accept the configuration [reported: $report]"
        return 0
    fi
    HTTPS_STATUS="HTTPS: container port $port, $kind"
}
_setup_https

# Start nginx (foreground - keeps container alive)
echo "  ✓ nginx (port ${NFA_HTTP_LISTEN_PORT:-80})"
echo ""
# NFA_PORT is normally a host-side compose variable and is not passed into
# the container; only print a URL when it is known. It may be 'port' or 'ip:port'.
case "${NFA_PORT:-}" in
    "")  echo "NFA is ready! Web UI on container port ${NFA_HTTP_LISTEN_PORT:-80} (use the host port published to it)" ;;
    *:*) echo "NFA is ready! Access: http://${NFA_PORT}" ;;
    *)   echo "NFA is ready! Access: http://localhost:${NFA_PORT}" ;;
esac
# Only with NFA_HTTPS_PORT: the TLS listener's port, or why there is none.
case "$HTTPS_STATUS" in
    "") ;;
    ⚠*) echo "  $HTTPS_STATUS" >&2 ;;
    *)  echo "  $HTTPS_STATUS" ;;
esac
if [ "$SSHD_ENABLED" = true ]; then
    echo "  SSH: container port 2033 (reachable only if published or with host networking)"
else
    echo "  SSH: off (only with NFA_SSHD=yes); use 'docker exec' for a shell"
fi
# The VRF line is printed first thing; repeat it where the log is usually read.
[ -z "$MGMT_VRF_STATUS" ] || echo "  $MGMT_VRF_STATUS"
[ -z "$MGMT_RULE_WARNING" ] || echo "  $MGMT_RULE_WARNING"
echo ""

# A release that was put in from inside the container is kept once the web
# server of this start answers, and the version that runs is then noted beside
# the data. Not before: "nginx -t" passes a port that is taken, and nginx ends
# at once when it is started on one. The question is asked from the
# background, with the request of the image's health check, because nginx
# takes the place of this script. A start that never answers keeps nothing,
# and the start after it takes the release out again.
if [ -f /usr/local/libexec/nfa-inplace-update.py ]; then
    # With host networking another NFA can answer while this nginx retries
    # a failed bind. The master writes its PID after binding its listeners.
    # Remove a stale PID first: exec keeps this shell's PID across restarts
    # of the container too (normally PID 1).
    rm -f /run/nginx.pid
    if [ -f "$NFA_INPLACE_DIR/pending/complete" ]; then
        python3 /usr/local/libexec/nfa-inplace-update.py renew --state-dir "$NFA_INPLACE_DIR" || true
    fi
    attempts=0
    (
        while sleep 2; do
            [ "$(cat /run/nginx.pid 2>/dev/null)" = "$$" ] || continue
            if nfa-vrf curl -fsS --max-time 10 "http://127.0.0.1:${NFA_HTTP_LISTEN_PORT:-80}/auth-api?action=check" -w '%{http_code}:%{exitcode}' 2>/dev/null \
                    | /usr/bin/python3 -I -c 'import json,sys; s=sys.stdin.buffer.read(); sys.exit(0 if s.endswith(b"200:0") and type(json.loads(s[:-5]).get("authenticated")) is bool else 1)' 2>/dev/null; then
                if python3 /usr/local/libexec/nfa-inplace-update.py started --state-dir "$NFA_INPLACE_DIR"; then
                    break
                fi
                attempts=$((attempts + 1))
                if [ "$attempts" -ge 3 ]; then
                    echo "ERROR: NFA could not confirm startup after three attempts. Check update state before restarting." >&2
                    break
                fi
                echo "WARNING: NFA could not confirm startup, retrying." >&2
            fi
        done
    ) </dev/null &
fi

exec nginx -g 'daemon off;'
