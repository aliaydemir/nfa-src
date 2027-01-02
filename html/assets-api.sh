#!/usr/bin/env bash
# Authenticated, validated Assets snapshot API.

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

guard_bootstrap_error() {
    printf 'Status: 500 Internal Server Error\n'
    printf 'Content-Type: application/json; charset=UTF-8\n'
    printf 'Cache-Control: no-store, no-cache, must-revalidate, max-age=0\n\n'
    printf '{"success":false,"error":"Authentication guard is unavailable"}\n'
    exit 0
}

AUTH_GUARD="$(dirname "$0")/auth-guard.sh"
[[ -r "$AUTH_GUARD" ]] || guard_bootstrap_error
source "$AUTH_GUARD" || guard_bootstrap_error
declare -F require_auth >/dev/null 2>&1 || guard_bootstrap_error
require_auth || guard_bootstrap_error

json_error() {
    local status=$1 message=$2
    printf 'Status: %s\n' "$status"
    printf 'Content-Type: application/json; charset=UTF-8\n'
    printf 'Cache-Control: no-store, no-cache, must-revalidate, max-age=0\n\n'
    python3 -c 'import json,sys; print(json.dumps({"success": False, "error": sys.argv[1]}))' \
        "$message"
    exit 0
}

[[ "${REQUEST_METHOD:-GET}" == "GET" ]] || \
    json_error "405 Method Not Allowed" "GET method required"

NFA_CONFIG_HELPER="${NFA_CONFIG_HELPER:-/usr/local/bin/nfa-config}"
if [[ -x "$NFA_CONFIG_HELPER" ]]; then
    if ! NFA_CONFIG_ASSIGNMENTS=$("$NFA_CONFIG_HELPER" --require-config \
        --require-key NFA_DIR 2>/dev/null); then
        json_error "500 Internal Server Error" \
            "Runtime configuration is missing or unreadable"
    fi
    eval "$NFA_CONFIG_ASSIGNMENTS" || \
        json_error "500 Internal Server Error" "Runtime configuration is invalid"
    unset NFA_CONFIG_ASSIGNMENTS
elif [[ -z "${NFA_DIR:-}" ]]; then
    json_error "500 Internal Server Error" \
        "Required runtime configuration helper is missing"
fi

# Freshness policy inputs for the Python reader: the explicit operator ceiling
# wins; otherwise it derives one from the collection cadence (NFA_CRON).
if [[ -n "${MONITOR_DATA_MAX_AGE_MINUTES:-}" ]]; then
    export MONITOR_DATA_MAX_AGE_MINUTES
fi
if [[ -n "${NFA_CRON:-}" ]]; then
    export NFA_CRON
fi

ASSETS_FILE="${NFA_ASSETS_FILE:-$NFA_DIR/assets.ini}"
PIPELINE_ASSETS_FILE="${NFA_PIPELINE_ASSETS_FILE:-$NFA_DIR/monitor-results/.pipeline-inputs/assets.ini}"
DEVICES_FILE="${NFA_DEVICES_FILE:-$NFA_DIR/devices.yaml}"
CACHE_FILE="$(dirname "$0")/device-cache.json"

if ! payload=$(PYTHONPATH="$NFA_DIR${PYTHONPATH:+:$PYTHONPATH}" \
    python3 - "$ASSETS_FILE" "$PIPELINE_ASSETS_FILE" "$DEVICES_FILE" "$CACHE_FILE" <<'PYTHON'
import json
import os
from pathlib import Path
import sys

try:
    from assets_api import (
        AssetReportError,
        configured_max_age_seconds,
        load_assets_payload,
    )
except Exception:
    print(json.dumps({"success": False, "error": "Assets API support is unavailable"}))
    raise SystemExit(1)

assets_candidates = []
for candidate in sys.argv[1:3]:
    resolved = str(Path(candidate))
    if resolved not in assets_candidates:
        assets_candidates.append(resolved)

errors = []
for candidate in assets_candidates:
    try:
        result = load_assets_payload(
            candidate,
            sys.argv[3],
            max_age_seconds=configured_max_age_seconds(),
            cache_path=sys.argv[4],
        )
    except AssetReportError as error:
        errors.append(str(error))
        continue
    except Exception:
        errors.append("Assets validation failed")
        continue
    if os.environ.get("NFA_AUTH_ROLE") != "admin":     # with that password an operator would have the Console that they do not get
        for row in result["rows"]:
            row["factory_password"] = ""
    print(json.dumps(result, separators=(",", ":")))
    raise SystemExit(0)

message = errors[0] if errors else "Assets report is unavailable"
print(json.dumps({"success": False, "error": message}))
raise SystemExit(1)
PYTHON
); then
    printf 'Status: 503 Service Unavailable\n'
    printf 'Content-Type: application/json; charset=UTF-8\n'
    printf 'Cache-Control: no-store, no-cache, must-revalidate, max-age=0\n\n'
    printf '%s\n' "$payload"
    exit 0
fi

printf 'Content-Type: application/json; charset=UTF-8\n'
printf 'Cache-Control: no-store, no-cache, must-revalidate, max-age=0\n\n'
printf '%s\n' "$payload"
