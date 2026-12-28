#!/usr/bin/env bash
# Config Collection Web Trigger Script
# Called by nginx via fcgiwrap. POST asks nfa-trigger to run get-configs.sh,
# GET says how far that request is.

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

source "$(dirname "$0")/auth-guard.sh"
require_admin

# Set HTTP headers
echo "Content-Type: application/json"
echo "Access-Control-Allow-Methods: GET, POST, OPTIONS"
echo "Access-Control-Allow-Headers: Content-Type"
echo "Cache-Control: no-store"
echo ""

# Handle CORS preflight
if [[ "$REQUEST_METHOD" == "OPTIONS" ]]; then
    echo '{"status": "ok", "message": "CORS preflight"}'
    exit 0
fi

TRIGGER_DIR="/var/lib/nfa/triggers"

# The state nfa-trigger wrote last. A request it has not taken up yet is
# queued. One that a later request replaced is answered with the later one:
# both collect the same.
if [[ "$REQUEST_METHOD" == "GET" ]]; then
    ASKED=""
    [[ "${QUERY_STRING:-}" =~ ^request=([0-9]+([.][0-9]+)*)$ ]] && ASKED=${BASH_REMATCH[1]}
    REQUEST="" STATE="" ATTEMPT=0 ATTEMPTS=0 UPDATED_AT=0 RETRY_AT=0 DETAIL=""
    while IFS= read -r line; do
        value=${line#*=}
        case "${line%%=*}" in
            request) [[ "$value" =~ ^[0-9]+([.][0-9]+)*$ ]] && REQUEST=$value ;;
            state) [[ "$value" =~ ^(running|waiting|retrying|success|failure)$ ]] && STATE=$value ;;
            attempt) [[ "$value" =~ ^[0-9]{1,9}$ ]] && ATTEMPT=$value ;;
            attempts) [[ "$value" =~ ^[0-9]{1,9}$ ]] && ATTEMPTS=$value ;;
            updated_at) [[ "$value" =~ ^[0-9]{1,12}$ ]] && UPDATED_AT=$value ;;
            retry_at) [[ "$value" =~ ^[0-9]{1,12}$ ]] && RETRY_AT=$value ;;
            detail) DETAIL=${value//\\/\\\\}; DETAIL=${DETAIL//\"/\\\"}; DETAIL=${DETAIL//[[:cntrl:]]/ } ;;
        esac
    done < <(cat -- "$TRIGGER_DIR/.configs_web_status" 2>/dev/null)
    if [[ -z "$REQUEST" || -z "$STATE" ]] ||
       { [[ -n "$ASKED" ]] && (( 10#${REQUEST%%.*} < 10#${ASKED%%.*} )); }; then
        [[ -n "$ASKED" ]] && STATE=queued || STATE=none
        printf '{"status":"%s","request":"%s"}\n' "$STATE" "$ASKED"
        exit 0
    fi
    NOW=$(date +%s)
    RETRY_IN=$(( RETRY_AT > NOW ? RETRY_AT - NOW : 0 ))
    AGE=$(( NOW > UPDATED_AT ? NOW - UPDATED_AT : 0 ))
    printf '{"status":"%s","request":"%s","attempt":%s,"attempts":%s,"updated_at":%s,"age":%s,"retry_in":%s,"detail":"%s"}\n' \
        "$STATE" "$REQUEST" "$ATTEMPT" "$ATTEMPTS" "$UPDATED_AT" "$AGE" "$RETRY_IN" "$DETAIL"
    exit 0
fi

if [ "$REQUEST_METHOD" != "POST" ]; then
    echo '{"status": "error", "message": "Only GET and POST are allowed"}'
    exit 1
fi

# The nfa-trigger daemon runs as NFA_USER and handles the actual collection.
# The token lives under /var/lib/nfa instead of sticky /tmp so an
# unprivileged local user cannot pre-create the fixed filename and pin the
# rename below to EPERM.
if ! mkdir -p -m 2770 "$TRIGGER_DIR" 2>/dev/null; then
    echo '{"status": "error", "message": "Trigger directory is unavailable"}'
    exit 1
fi
TRIGGER_FILE="$TRIGGER_DIR/.configs_web_trigger"
TRIGGER_NOW=$(date +%s%N 2>/dev/null || true)
[[ "$TRIGGER_NOW" =~ ^[0-9]+$ ]] || TRIGGER_NOW="$(date +%s)000000000"
TRIGGER_VALUE="${TRIGGER_NOW}.$$.$RANDOM"
TRIGGER_TEMP="${TRIGGER_FILE}.tmp.$$.$RANDOM"

if printf '%s\n' "$TRIGGER_VALUE" > "$TRIGGER_TEMP" 2>/dev/null &&
   mv -f "$TRIGGER_TEMP" "$TRIGGER_FILE" 2>/dev/null; then
    printf '{"status": "started", "request": "%s", "message": "Config collection queued"}\n' "$TRIGGER_VALUE"
else
    rm -f "$TRIGGER_TEMP" 2>/dev/null || true
    echo '{"status": "error", "message": "Failed to create config collection trigger"}'
fi
