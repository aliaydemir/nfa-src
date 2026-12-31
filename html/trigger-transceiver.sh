#!/usr/bin/env bash

# Trigger script for collect-transceiver-fw.sh
# Called by nginx/fcgiwrap to request an on-demand transceiver firmware scan.
# This only writes an opaque token; nfa-trigger (running as the NFA user)
# performs the actual collection. The collector enforces its own lock and
# minimum interval, so this endpoint never runs mlxlink itself.

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

source "$(dirname "$0")/auth-guard.sh"
require_admin

echo "Content-Type: application/json"
echo "Access-Control-Allow-Methods: POST, OPTIONS"
echo "Access-Control-Allow-Headers: Content-Type"
echo ""

# Handle OPTIONS request (preflight)
if [ "$REQUEST_METHOD" = "OPTIONS" ]; then
    echo ""
    exit 0
fi

# Only allow POST requests
if [ "$REQUEST_METHOD" != "POST" ]; then
    echo '{"status": "error", "message": "Only POST method is allowed"}'
    exit 1
fi

# The collector keeps a time between two scans. It refuses by itself, in a log: here "started" was said
[ ! -x /usr/local/bin/nfa-config ] || eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
now=$(date +%s); last=$(cat "${NFA_DIR:-}/.collect-transceiver-fw-last-run" 2>/dev/null); every=${TRANSCEIVER_FW_MIN_INTERVAL:-1800}
if [[ "$last" =~ ^[1-9][0-9]*$ && "$every" =~ ^[1-9][0-9]*$ ]] && (( last <= now && now - last < every )); then
    echo "{\"status\": \"error\", \"message\": \"the last scan began $(( (now - last) / 60 )) min ago, the next one can begin in $(( (last + every - now + 59) / 60 )) min\"}"
    exit 0
fi

# Create trigger file for nfa-trigger -> collect-transceiver-fw.sh
# The token lives under /var/lib/nfa instead of sticky /tmp so an
# unprivileged local user cannot pre-create the fixed filename and pin the
# rename below to EPERM.
TRIGGER_DIR="/var/lib/nfa/triggers"
if ! mkdir -p -m 2770 "$TRIGGER_DIR" 2>/dev/null; then
    echo '{"status": "error", "message": "Trigger directory is unavailable"}'
    exit 1
fi
TRIGGER_FILE="$TRIGGER_DIR/.transceiver_web_trigger"
TRIGGER_NOW=$(date +%s%N 2>/dev/null || true)
[[ "$TRIGGER_NOW" =~ ^[0-9]+$ ]] || TRIGGER_NOW="$(date +%s)000000000"
TRIGGER_VALUE="${TRIGGER_NOW}.$$.$RANDOM"
TRIGGER_TEMP="${TRIGGER_FILE}.tmp.$$.$RANDOM"

if printf '%s\n' "$TRIGGER_VALUE" > "$TRIGGER_TEMP" 2>/dev/null &&
   mv -f "$TRIGGER_TEMP" "$TRIGGER_FILE" 2>/dev/null; then
    echo '{"status": "success", "message": "Transceiver firmware analysis triggered"}'
else
    rm -f "$TRIGGER_TEMP" 2>/dev/null || true
    echo '{"status": "error", "message": "Failed to create trigger file"}'
    exit 1
fi
