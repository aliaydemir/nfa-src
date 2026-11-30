#!/bin/bash
# Fabric Scan Cron Job - runs diff playbook daily
# Scheduled: 03:33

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
    python3 "${NFA_DIR:-$(dirname "$0")}/fabric_transactions.py" "$ANSIBLE_DIR" || exit 1
fi

# Run diff playbook and capture output
OUTPUT=$(ansible-playbook playbooks/diff_switch_configs.yaml 2>&1)
PLAYBOOK_STATUS=$?

# A failed scan must not overwrite the cache as "no pending devices"
if [[ $PLAYBOOK_STATUS -ne 0 ]]; then
    echo "fabric-scan-cron: diff playbook failed (exit $PLAYBOOK_STATUS); keeping existing cache" >&2
    printf '%s\n' "$OUTPUT" | tail -20 >&2
    exit 1
fi

# Parse pending devices from output
# Get valid hostnames from inventory for matching
VALID_HOSTS=""
if [[ -d "$ANSIBLE_DIR/inventory/host_vars" ]]; then
    VALID_HOSTS=$(find "$ANSIBLE_DIR/inventory/host_vars" -maxdepth 1 -type f \( -name '*.yaml' -o -name '*.yml' \) -exec basename {} \; | sed -E 's/\.ya?ml$//')
fi

PENDING=""
UNCHECKED=""
SECTION=""
while IFS= read -r line; do
    if [[ "$line" == *"SWITCHES WITH CHANGES"* ]]; then
        SECTION=changes
        continue
    fi
    # Hosts the run could not check are listed by name in their own sections
    if [[ "$line" == *"UNREACHABLE SWITCHES"* || "$line" == *"SWITCHES WITHOUT DIFF RESULT"* ]]; then
        SECTION=unchecked
        continue
    fi
    if [[ -n "$SECTION" ]]; then
        if [[ "$line" == *"PLAY RECAP"* ]]; then
            break
        fi
        # Extract hostname - match any word followed by : and "change(s)"
        # Generic pattern: "✗ HOSTNAME: N change(s)" or "HOSTNAME: N changes"
        if [[ "$SECTION" == changes && "$line" =~ ([A-Za-z0-9_.-]+):[[:space:]]*[0-9]+[[:space:]]+change ]]; then
            HOSTNAME="${BASH_REMATCH[1]}"
            # Validate against inventory if available
            if [[ -z "$VALID_HOSTS" ]] || printf '%s\n' "$VALID_HOSTS" | grep -Fxq -- "$HOSTNAME"; then
                [[ -n "$PENDING" ]] && PENDING="$PENDING,"
                PENDING="$PENDING\"$HOSTNAME\""
            fi
        fi
        # "⚠ HOSTNAME" or "⚠ HOSTNAME (reachable but diff did not complete)"
        if [[ "$SECTION" == unchecked && "$line" =~ ⚠[[:space:]]+([A-Za-z0-9_.-]+) ]]; then
            HOSTNAME="${BASH_REMATCH[1]}"
            if [[ -z "$VALID_HOSTS" ]] || printf '%s\n' "$VALID_HOSTS" | grep -Fxq -- "$HOSTNAME"; then
                UNCHECKED="$UNCHECKED$HOSTNAME"$'\n'
            fi
        fi
    fi
done <<< "$OUTPUT"

# "Not checked" is not "in sync": a device this run could not check keeps the
# pending mark the previous scan gave it.
if [[ -n "$UNCHECKED" ]]; then
    PREVIOUS_PENDING=$(python3 -c 'import json, sys
try:
    devices = json.load(open(sys.argv[1])).get("pendingDevices", [])
    print("\n".join(d for d in devices if isinstance(d, str)))
except Exception:
    pass' "$CACHE_FILE" 2>/dev/null)
    # An earlier mark is older than a deploy that applied the host after the
    # previous scan, so it must not come back only because the host could not
    # be checked now. The deploy playbook leaves backups/<run>/<host>-result.json;
    # the newest one decides (a later restore or failed deploy keeps the mark).
    # No such file, or anything unreadable in it, keeps the mark as well.
    applied_since_previous_scan() {
        python3 -c 'import glob, json, os, sys
from datetime import datetime, timezone
cache_file, project, host = sys.argv[1:4]
scanned = json.load(open(cache_file)).get("timestamp") or 0
newest = None
for path in glob.glob(os.path.join(glob.escape(project), "backups", "*", glob.escape(host) + "-result.json")):
    try:
        result = json.load(open(path))
        finished = datetime.strptime(result["finished_utc"], "%Y-%m-%dT%H:%M:%SZ")
        finished = finished.replace(tzinfo=timezone.utc).timestamp() * 1000
    except Exception:
        continue
    if newest is None or finished > newest[0]:
        newest = (finished, result)
applied = (newest is not None and newest[0] > scanned
           and newest[1].get("playbook") == "deploy" and newest[1].get("status") == "applied")
sys.exit(0 if applied else 1)' "$CACHE_FILE" "$ANSIBLE_DIR" "$1" 2>/dev/null
    }
    KEPT=0
    DEPLOYED=0
    while IFS= read -r HOSTNAME; do
        [[ -n "$HOSTNAME" ]] || continue
        if printf '%s\n' "$PREVIOUS_PENDING" | grep -Fxq -- "$HOSTNAME" && [[ ",$PENDING," != *",\"$HOSTNAME\","* ]]; then
            if applied_since_previous_scan "$HOSTNAME"; then
                DEPLOYED=$((DEPLOYED + 1))
                continue
            fi
            [[ -n "$PENDING" ]] && PENDING="$PENDING,"
            PENDING="$PENDING\"$HOSTNAME\""
            KEPT=$((KEPT + 1))
        fi
    done <<< "$UNCHECKED"
    echo "fabric-scan-cron: $(printf '%s' "$UNCHECKED" | grep -c .) device(s) could not be checked (unreachable or no diff result); kept $KEPT earlier pending mark(s)" >&2
    if [[ $DEPLOYED -gt 0 ]]; then
        echo "fabric-scan-cron: $DEPLOYED earlier pending mark(s) not kept: deployed after the previous scan" >&2
    fi
fi

# Write JSON cache atomically so web readers never observe a partial file
TIMESTAMP=$(date +%s)000
TMP_FILE="$CACHE_FILE.tmp.$$"
echo "{\"timestamp\":$TIMESTAMP,\"pendingDevices\":[$PENDING]}" | \
    "${NFA_PRIV[@]}" tee "$TMP_FILE" > /dev/null
"${NFA_PRIV[@]}" chown "${NFA_USER:-$(whoami)}:www-data" "$TMP_FILE"
"${NFA_PRIV[@]}" chmod 664 "$TMP_FILE"
"${NFA_PRIV[@]}" mv -f "$TMP_FILE" "$CACHE_FILE"
