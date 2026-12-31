#!/bin/bash
# auth-guard.sh — shared session/role guard for backend APIs
#
# Usage at the top of an *-api.sh:
#   source "$(dirname "$0")/auth-guard.sh"
#   require_auth                 # any logged-in user (admin or operator)
#   require_admin                # admin only
#   require_auth_or_cable        # a logged-in user, or a Cable Check session
#
# After require_auth/require_admin, these vars are set:
#   NFA_AUTH_USER, NFA_AUTH_ROLE
#
# Behavior:
#   - 401 if no/expired session
#   - 403 if admin required but role is not admin
#   - 403 for a Cable Check session, except under require_auth_or_cable

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

NFA_GUARD_SESSIONS_DIR="/var/lib/nfa/sessions"
NFA_GUARD_CONFIG_FILE="/etc/nfa.conf"
NFA_GUARD_CONFIG_LOCK="/etc/nfa.conf.lock"

# Cable Check: the login page opens a session without a password for people
# who do cabling work (auth-api.sh, action=cable). Its role is "cable", which
# no account has. require_auth and require_admin refuse that role, so every
# API and every gated file is closed to it unless it is named in this file:
# require_auth_or_cable for the APIs the Cable Check views call, and the
# list in _guard_cable_may_read for the session gate. The session counts only
# while CABLE_CHECK in /etc/nfa.conf is not switched off.
NFA_GUARD_CABLE_ROLE="cable"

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

_guard_is_cable() {
    [[ "$NFA_AUTH_ROLE" == "$NFA_GUARD_CABLE_ROLE" ]]
}

# CABLE_CHECK or PUBLIC_EXPORTS in /etc/nfa.conf: on unless a line switches it
# off. A file that is there and cannot be read counts as off; so does one line
# that says off among several, or says neither ("false;"), and one that is
# locked for more than a second. A comment behind the value is none of it.
_guard_switch_on() {
    local program='{ name = $1; gsub(/^[ \t]*(export[ \t]+)?|[ \t]+$/, "", name) }
        name == key {
            value = tolower(substr($0, index($0, "=") + 1))
            sub(/[ \t]#.*$/, "", value)
            gsub(/^[ \t"\047]+|[ \t\r"\047]+$/, "", value)
            if (value !~ /^(true|1|yes|y|on)?$/) off = 1
        }
        END { exit off ? 1 : 0 }'
    [ -e "$NFA_GUARD_CONFIG_FILE" ] || return 0
    [ -r "$NFA_GUARD_CONFIG_FILE" ] || return 1
    if [ -e "$NFA_GUARD_CONFIG_LOCK" ] && command -v flock >/dev/null 2>&1; then
        flock -s -w 1 "$NFA_GUARD_CONFIG_LOCK" awk -F= -v key="$1" "$program" "$NFA_GUARD_CONFIG_FILE" 2>/dev/null
    else
        awk -F= -v key="$1" "$program" "$NFA_GUARD_CONFIG_FILE" 2>/dev/null
    fi
}

# What a Cable Check session may read behind the session gate: the three
# reports that stand next to the LLDP page, and the files the pages
# load, the last six of them where the exports need a session. The request is matched as the client sent it, before nginx decodes
# and normalises it: an encoded or dotted path that nginx would resolve to
# one of these names is not in the list.
_guard_cable_may_read() {
    local uri="${1%%\?*}"
    case "$uri" in
        /monitor-results/link-flap-analysis.html|\
        /monitor-results/ber-analysis.html|\
        /monitor-results/hardware-analysis.html|\
        /monitor-results/active-p2p.json|\
        /monitor-results/transceiver_inventory.json|\
        /monitor-results/.nfa-stale|\
        /monitor-results/.nfa-current.json|\
        /lldp_results.ini|\
        /problems-lldp_results.ini|\
        /display-aliases.json|\
        /topology/topology.js|\
        /ber/export_json|\
        /flap/export_json)
            return 0 ;;
    esac
    # The BER page reads the history of one device when a row is opened.
    [[ "$uri" =~ ^/monitor-results/ber-history/[A-Za-z0-9][A-Za-z0-9_.()-]*\.json$ ]]
}

require_auth() {
    _guard_load_session
    if _guard_is_cable; then
        _guard_deny 403 "Not available to a Cable Check session"
    fi
}

require_admin() {
    _guard_load_session
    if [[ "$NFA_AUTH_ROLE" != "admin" ]]; then
        _guard_deny 403 "Admin privileges required"
    fi
}

# For the APIs the Cable Check views call: the session of an account, or a
# Cable Check session while Cable Check is on.
require_auth_or_cable() {
    _guard_load_session
    if _guard_is_cable && ! _guard_switch_on CABLE_CHECK; then
        _guard_deny 401 "Cable Check is switched off"
    fi
}

# Run directly instead of sourced: the nginx auth_request subrequest for the
# session-gated static directories (/configs/, /hstr/, /monitor-results/), and
# with NFA_GATE_PUBLIC for the exports, the LLDP results and the topology files,
# which everybody may read while PUBLIC_EXPORTS is not switched off.
# The guard answers 401 itself; a valid session gets an empty 204 and nginx
# then serves the requested file. A Cable Check session gets it only for the
# files named above (nginx passes the request line as NFA_GATE_URI) and 403
# for every other one.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    if [[ "${NFA_GATE_PUBLIC:-}" != 1 ]] || ! _guard_switch_on PUBLIC_EXPORTS; then
        _guard_load_session
        if _guard_is_cable; then
            _guard_switch_on CABLE_CHECK || _guard_deny 401 "Cable Check is switched off"
            _guard_cable_may_read "${NFA_GATE_URI:-}" \
                || _guard_deny 403 "Not available to a Cable Check session"
        fi
    fi
    echo "Status: 204 No Content"
    echo ""
fi
