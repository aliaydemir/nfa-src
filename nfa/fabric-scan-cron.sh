#!/bin/bash
# Fabric Scan Cron Job - runs diff playbook daily
# Scheduled: 03:33

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

if [[ -x /usr/local/bin/nfa-config ]]; then
    eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
fi

CACHE_FILE="$WEB_ROOT/fabric-scan-cache.json"
CACHE_DIR=$(dirname "$CACHE_FILE")

# Publication stages a sibling temporary inside the cache directory and renames
# it, so it only needs privilege when this account cannot write to that
# directory. Decide once, before the playbook runs: the previous check tested the
# cache file itself, which is the wrong object for a create-and-rename and took
# the escalating branch whenever the file was merely absent. Escalation is never
# interactive because this runs from cron, where a bare sudo has no tty.
declare -a NFA_PRIV=()
if [[ ! -w "$CACHE_DIR" ]]; then
    if sudo -n true 2>/dev/null; then
        NFA_PRIV=(sudo -n)
    else
        echo "fabric-scan-cron: $CACHE_DIR is not writable by $(id -un) and passwordless sudo is unavailable" >&2
        exit 1
    fi
fi

# Resolve a relative invocation before switching to the Ansible project.
SCRIPT_DIR="${NFA_DIR:-$(cd "$(dirname "$0")" && pwd)}" || exit 1
cd "$ANSIBLE_DIR" || exit 1

# Use the same lock as Fabric edits, deploys, telemetry and provisioning.
FABRIC_LOCK_DIR="${FABRIC_LOCK_DIR:-$WEB_ROOT/.locks}"
FABRIC_LOCK_FILE="${FABRIC_LOCK_FILE:-$FABRIC_LOCK_DIR/fabric-api.lock}"
mkdir -p "$FABRIC_LOCK_DIR" || exit 1
chgrp "${FABRIC_LOCK_GROUP:-www-data}" "$FABRIC_LOCK_DIR" 2>/dev/null || true
chmod 2770 "$FABRIC_LOCK_DIR" 2>/dev/null || true
(umask 0007; : >>"$FABRIC_LOCK_FILE") || exit 1
chmod 660 "$FABRIC_LOCK_FILE" 2>/dev/null || true
exec 9>>"$FABRIC_LOCK_FILE" || exit 1
if ! flock -n 9; then
    echo "fabric-scan-cron: config operation in progress; keeping existing cache" >&2
    exit 75
fi
if [[ -f "$ANSIBLE_DIR/.nfa-write-journal.json" ]]; then
    python3 "$SCRIPT_DIR/fabric_transactions.py" "$ANSIBLE_DIR" || exit 1
fi

# Run diff playbook as the pages do, and capture output
OUTPUT=$(bash "$SCRIPT_DIR/run-playbook.sh" "$ANSIBLE_DIR" playbooks/diff_switch_configs.yaml 2>&1)
PLAYBOOK_STATUS=$?

# A failed scan must not overwrite the cache as "no pending devices"
if [[ $PLAYBOOK_STATUS -ne 0 ]]; then
    echo "fabric-scan-cron: diff playbook failed (exit $PLAYBOOK_STATUS); keeping existing cache" >&2
    printf '%s\n' "$OUTPUT" | tail -20 >&2
    exit 1
fi

# Validate the summary before the first write. Ansible can return zero even
# when its inventory matched no hosts.
SCAN=$(python3 "$SCRIPT_DIR/fabric_scan.py" "$CACHE_FILE" <<<"$OUTPUT") || exit 1

# Stage beside the live file. A partial write or permission failure must
# leave both the contents and the timestamp of the previous scan intact.
TMP_FILE=$("${NFA_PRIV[@]}" mktemp "$CACHE_FILE.tmp.XXXXXXXX") || exit 1
trap '"${NFA_PRIV[@]}" rm -f -- "$TMP_FILE"' EXIT
if ! "${NFA_PRIV[@]}" tee "$TMP_FILE" > /dev/null <<<"$SCAN" ||
   ! "${NFA_PRIV[@]}" cmp -s "$TMP_FILE" - <<<"$SCAN" ||
   ! "${NFA_PRIV[@]}" chown "${NFA_USER:-$(whoami)}:${FABRIC_LOCK_GROUP:-www-data}" "$TMP_FILE" ||
   ! "${NFA_PRIV[@]}" chmod 664 "$TMP_FILE" ||
   ! "${NFA_PRIV[@]}" mv -f "$TMP_FILE" "$CACHE_FILE"; then
    echo "fabric-scan-cron: cannot publish scan, keeping existing cache" >&2
    exit 1
fi
trap - EXIT
