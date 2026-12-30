#!/usr/bin/env bash
# edit-topology.sh - Read/Write topology.dot via CGI
# Called by nginx fcgiwrap

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

source "$(dirname "$0")/auth-guard.sh"
require_admin

# Load config with fallback
if [[ -x /usr/local/bin/nfa-config ]]; then
    eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
fi
WEB_ROOT="${WEB_ROOT:-/var/www/html}"
NFA_DIR="${NFA_DIR:-/home/nfa/nfa}"
NFA_USER="${NFA_USER:-nfa}"
PROVISION_STATE_DIR="${NFA_PROVISION_STATE_DIR:-/var/lib/nfa/provision-state}"
DIRECT_WRITE_STATE_DIR="${NFA_DIRECT_WRITE_STATE_DIR:-$PROVISION_STATE_DIR/config-write-journals}"
SETUP_SAFETY="$(dirname "$0")/setup_safety.py"

# topology.dot is stored in web root for www-data access
# A symlink in ~/nfa/topology.dot points to this file
TOPOLOGY_FILE="$WEB_ROOT/topology.dot"

# Read request method
METHOD="${REQUEST_METHOD:-GET}"

# Output headers
echo "Content-Type: application/json"
echo "Cache-Control: no-store"
echo "X-Content-Type-Options: nosniff"
echo ""

if [ "$METHOD" = "GET" ]; then
    if [ ! -f "$SETUP_SAFETY" ]; then
        echo '{"success": false, "error": "Setup safety helper is missing; repair the installation"}'
        exit 0
    fi
    ARGS=("$SETUP_SAFETY" read-text --editor --target "$TOPOLOGY_FILE" \
        --managed-root "$WEB_ROOT" --managed-root "$NFA_DIR" \
        --direct-write-state-dir "$DIRECT_WRITE_STATE_DIR")
    RESULT=$(sudo -n -H -u "$NFA_USER" /usr/bin/bash -c \
        'exec python3 "$@"' -- "${ARGS[@]}" 2>/dev/null)
    if [ -n "$RESULT" ]; then
        echo "$RESULT"
    else
        echo '{"success": false, "error": "Failed to recover or read topology.dot"}'
    fi
    
elif [ "$METHOD" = "POST" ]; then
    if [ ! -f "$SETUP_SAFETY" ]; then
        echo '{"success": false, "error": "Setup safety helper is missing; repair the installation"}'
        exit 0
    fi
    ARGS=("$SETUP_SAFETY" save-topology --request-json --target "$TOPOLOGY_FILE" --managed-root "$WEB_ROOT" --managed-root "$NFA_DIR" --direct-write-state-dir "$DIRECT_WRITE_STATE_DIR")
    # Newer installs provide a shared semantic parser. Keep Setup compatible
    # with older installs by treating it as an additive check when present.
    if [ -f "$NFA_DIR/topology_edges.py" ]; then
        ARGS+=(--topology-parser "$NFA_DIR/topology_edges.py")
    fi
    # Pass the FastCGI request stream straight to the helper's bounded reader.
    # Byte-at-a-time dd and a shell copy made large topologies needlessly slow.
    RESULT=$(sudo -n -H -u "$NFA_USER" /usr/bin/bash -c 'exec python3 "$@"' -- "${ARGS[@]}" 2>/dev/null)
    if [ -z "$RESULT" ]; then
        echo '{"success": false, "error": "Failed to validate or atomically save topology.dot"}'
    else
        RESULT="$RESULT" python3 -c 'import json,os
r=json.loads(os.environ["RESULT"])
if r.get("success"):
    r["message"]=("Topology saved through a journaled legacy direct-file mount"
                  if r.get("atomic") is False else "Topology saved successfully")
print(json.dumps(r))' 2>/dev/null || echo "$RESULT"
    fi
else
    echo "{\"success\": false, \"error\": \"Invalid method\"}"
fi
