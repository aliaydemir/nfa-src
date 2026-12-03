#!/bin/bash
# auth-guard.sh — shared session/role guard for backend APIs
#
# Usage at the top of an *-api.sh:
#   source "$(dirname "$0")/auth-guard.sh"
#   require_auth                 # any logged-in user (admin or operator)
#   require_admin                # admin only
#
# After require_auth/require_admin, these vars are set:
#   NFA_AUTH_USER, NFA_AUTH_ROLE
#
# Behavior:
#   - 401 if no/expired session
#   - 403 if admin required but role is not admin

NFA_GUARD_SESSIONS_DIR="/var/lib/nfa/sessions"

# The session cookie of this installation is nfa_session_<id>, as auth-api.sh
# names it at login: two NFAs on one host name keep their sessions apart.
# Without an id the name is the one every installation had.
_guard_cookie_name() {
    local id=""
    if [ -r "$NFA_GUARD_SESSIONS_DIR/.cookie-id" ]; then
        IFS= read -r id < "$NFA_GUARD_SESSIONS_DIR/.cookie-id" || true
    fi
    if [[ "$id" =~ ^[a-f0-9]{8}$ ]]; then
        printf 'nfa_session_%s' "$id"
    else
        printf 'nfa_session'
    fi
}

_guard_cookie_value() {
    # Anchor to the exact cookie name and take the first match only, so a
    # stale scoped cookie (e.g. old_nfa_session or a Path-scoped duplicate)
    # cannot pollute the extracted token.
    echo "$HTTP_COOKIE" | tr ';' '\n' | grep -E "^[[:space:]]*$1=" | head -n1 | cut -d'=' -f2- | tr -d ' '
}

_guard_get_cookie() {
    # The cookie of this installation comes first. A session that was opened
    # while the cookie was nfa_session for every NFA is still found there.
    local name token
    name=$(_guard_cookie_name)
    token=$(_guard_cookie_value "$name") || true
    if [ "$name" != "nfa_session" ] \
            && { [[ ! "$token" =~ ^[A-Fa-f0-9]{64}$ ]] || [ ! -f "$NFA_GUARD_SESSIONS_DIR/$token" ]; }; then
        token=$(_guard_cookie_value nfa_session) || true
    fi
    printf '%s\n' "$token"
}

_guard_deny() {
    local code="$1"; shift
    local msg="$*"
    echo "Status: $code"
    echo "Content-Type: application/json"
    echo ""
    echo "{\"success\": false, \"error\": \"$msg\"}"
    exit 0
}

_guard_load_session() {
    [[ -n "$NFA_AUTH_ROLE" ]] && return 0
    local token=$(_guard_get_cookie)
    if [[ ! "$token" =~ ^[A-Fa-f0-9]{64}$ ]]; then
        _guard_deny 401 "Not authenticated"
    fi
    local f="$NFA_GUARD_SESSIONS_DIR/$token"
    if [[ ! -f "$f" ]]; then
        _guard_deny 401 "Not authenticated"
    fi
    local expiry=$(head -1 "$f" 2>/dev/null)
    local now=$(date +%s)
    if [[ -z "$expiry" ]] || [[ "$now" -gt "$expiry" ]]; then
        rm -f "$f" 2>/dev/null
        _guard_deny 401 "Session expired"
    fi
    NFA_AUTH_USER=$(sed -n '2p' "$f" 2>/dev/null)
    NFA_AUTH_ROLE=$(sed -n '3p' "$f" 2>/dev/null)
    export NFA_AUTH_USER NFA_AUTH_ROLE
}

require_auth() {
    _guard_load_session
}

require_admin() {
    _guard_load_session
    if [[ "$NFA_AUTH_ROLE" != "admin" ]]; then
        _guard_deny 403 "Admin privileges required"
    fi
}

# Run directly instead of sourced: the nginx auth_request subrequest for the
# session-gated static directories (/configs/, /hstr/, /monitor-results/).
# require_auth answers 401 itself; a valid session gets an empty 204 and nginx
# then serves the requested file.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    require_auth
    echo "Status: 204 No Content"
    echo ""
fi
