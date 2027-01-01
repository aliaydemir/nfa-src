#!/bin/bash
# NFA Authentication API
# Handles login, logout, session management, and password changes

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

# Configuration
USERS_FILE="/etc/nfa-users.conf"
USERS_LOCK_FILE="/etc/nfa-users.conf.lock"
AUTH_USERS_HELPER="/usr/local/libexec/nfa-auth-users.py"
NFA_CONFIG_FILE="/etc/nfa.conf"
NFA_CONFIG_LOCK="/etc/nfa.conf.lock"
SESSIONS_DIR="/var/lib/nfa/sessions"
COOKIE_ID_FILE="$SESSIONS_DIR/.cookie-id"
SESSION_TIMEOUT=28800  # 8 hours in seconds
REMEMBER_TIMEOUT=604800  # 7 days in seconds

# Cable Check: the button under Sign In opens a session without a password
# for people who do cabling work. It belongs to no account: its role is one
# no account has, and auth-guard.sh accepts that role only for the Cable
# Check views and what they load. Everybody who asks gets the same session,
# so that asking again and again leaves no more than a few files behind: it
# lasts 12 hours, and a new one is opened once less than 8 hours are left, so
# a click gives a working day. CABLE_CHECK=false in /etc/nfa.conf switches
# Cable Check off, for the sessions that are open as well.
CABLE_ROLE="cable"
CABLE_USER="cable-check@guest"  # not a name an account can have
CABLE_TOKEN_FILE="$SESSIONS_DIR/.cable-token"
CABLE_TIMEOUT=43200
CABLE_RENEW_BEFORE=28800

# Ensure sessions directory exists
mkdir -p "$SESSIONS_DIR" 2>/dev/null
chmod 700 "$SESSIONS_DIR" 2>/dev/null

# Get action from query string
ACTION=$(echo "$QUERY_STRING" | sed -n 's/.*action=\([^&]*\).*/\1/p')

# Read POST data if present (-r: keep literal backslashes from scripted clients)
if [ "$REQUEST_METHOD" = "POST" ]; then
    read -r -n "$CONTENT_LENGTH" POST_DATA
fi

# Function to get POST parameter (f2-: keep '=' inside values; unquote_plus:
# form-encoding sends '+' for space)
get_post_param() {
    echo "$POST_DATA" | tr '&' '\n' | grep "^$1=" | cut -d'=' -f2- | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote_plus(sys.stdin.read().strip()))"
}

# Function to generate random token
generate_token() {
    openssl rand -hex 32
}

# Function to hash password
hash_password() {
    printf '%s' "$1" | openssl dgst -sha256 | awk '{print $2}'
}

auth_users_mutate() {
    local action="$1" username="$2" password_hash="${3:-}"
    local payload result status
    payload=$(AUTH_MUTATION_ACTION="$action" \
        AUTH_MUTATION_USERNAME="$username" \
        AUTH_MUTATION_PASSWORD_HASH="$password_hash" \
        python3 -c 'import json,os
request={"action":os.environ["AUTH_MUTATION_ACTION"],
         "username":os.environ["AUTH_MUTATION_USERNAME"]}
password_hash=os.environ.get("AUTH_MUTATION_PASSWORD_HASH", "")
if password_hash:
    request["password_hash"]=password_hash
print(json.dumps(request, separators=(",", ":")))') || {
        echo '{"success":false,"error":"Could not encode users mutation"}'
        return 2
    }
    result=$(printf '%s' "$payload" | sudo -n "$AUTH_USERS_HELPER" 2>/dev/null)
    status=$?
    if [ -z "$result" ]; then
        echo '{"success":false,"error":"Users mutation helper failed; repair the installation"}'
        return 2
    fi
    printf '%s\n' "$result"
    return "$status"
}

# The session cookie of this installation is nfa_session_<id>. A browser keeps
# cookies per host name, not per port: with one name for every NFA, a login to
# one NFA replaced the session of another one on the same host (a container
# published on another port, say), which then answered "Not authenticated".
# The id is made by the first login and lives with the sessions; the files of
# the session store that are walked below are matched with *, which leaves it
# out. Without an id the name is the one every installation had.
session_cookie_name() {
    local id=""
    if [ -r "$COOKIE_ID_FILE" ]; then
        IFS= read -r id < "$COOKIE_ID_FILE" || true
    fi
    if [[ "$id" =~ ^[a-f0-9]{8}$ ]]; then
        printf 'nfa_session_%s' "$id"
    else
        printf 'nfa_session'
    fi
}

make_session_cookie_id() {
    local tmp
    tmp=$(mktemp "$SESSIONS_DIR/.cookie-id.XXXXXX" 2>/dev/null) || return 0
    if openssl rand -hex 4 > "$tmp" 2>/dev/null; then
        # ln does not replace: of two first logins, both use the id that got
        # there first. A file that holds no id is replaced.
        if ! ln "$tmp" "$COOKIE_ID_FILE" 2>/dev/null \
                && [ "$(session_cookie_name)" = "nfa_session" ]; then
            mv -f "$tmp" "$COOKIE_ID_FILE" 2>/dev/null
        fi
    fi
    rm -f "$tmp" 2>/dev/null
}

# The header that hands the session $TOKEN to the browser, for a login and
# for Cable Check alike. COOKIE_EXPIRY is "Max-Age=<seconds>;" or empty.
write_session_cookie() {
    # A session opened over TLS (nginx passes HTTPS=on) is never sent
    # over http:// again. A login over plain HTTP gets the header it
    # always got: port 80 has to keep working.
    if [ "$HTTPS" = "on" ]; then
        COOKIE_SECURE="Secure; "
    else
        COOKIE_SECURE=""
    fi
    COOKIE_NAME=$(session_cookie_name)
    if [ "$COOKIE_NAME" = "nfa_session" ]; then
        make_session_cookie_id
        COOKIE_NAME=$(session_cookie_name)
    fi
    echo "Set-Cookie: $COOKIE_NAME=$TOKEN; Path=/; HttpOnly; SameSite=Strict; ${COOKIE_SECURE}$COOKIE_EXPIRY"
}

# The value of one cookie
cookie_value() {
    # Anchor to the exact cookie name and take the first match only, so a
    # stale scoped cookie (e.g. old_nfa_session or a Path-scoped duplicate)
    # cannot pollute the extracted token.
    echo "$HTTP_COOKIE" | tr ';' '\n' | grep -E "^[[:space:]]*$1=" | head -n1 | cut -d'=' -f2- | tr -d ' '
}

# Function to get cookie
get_cookie() {
    # The cookie of this installation comes first. A session that was opened
    # while the cookie was nfa_session for every NFA is still found there.
    local name token
    name=$(session_cookie_name)
    token=$(cookie_value "$name") || true
    if [ "$name" != "nfa_session" ] \
            && { ! valid_token "$token" || [ ! -f "$SESSIONS_DIR/$token" ]; }; then
        token=$(cookie_value nfa_session) || true
    fi
    printf '%s\n' "$token"
}

valid_token() {
    [[ "$1" =~ ^[A-Fa-f0-9]{64}$ ]]
}

json_escape() {
    python3 -c 'import json,sys; print(json.dumps(sys.stdin.read().rstrip("\n")))'
}

get_nfa_hostname() {
    local value=""
    if [ -r "$NFA_CONFIG_FILE" ]; then
        if [ -e "$NFA_CONFIG_LOCK" ] && command -v flock >/dev/null 2>&1; then
            # A second is enough for every program that writes it; somebody
            # who holds it for longer must not keep everybody out
            value=$(flock -s -w 1 "$NFA_CONFIG_LOCK" awk -F= \
                '$1 == "NFA_HOSTNAME" { print substr($0, index($0, "=") + 1); exit }' \
                "$NFA_CONFIG_FILE" 2>/dev/null) || value=""
        else
            value=$(awk -F= \
                '$1 == "NFA_HOSTNAME" { print substr($0, index($0, "=") + 1); exit }' \
                "$NFA_CONFIG_FILE" 2>/dev/null) || value=""
        fi
    fi
    value=${value%%[[:space:]]#*}       # a comment behind it
    value=${value%"${value##*[![:space:]]}"}
    case "$value" in
        \"*\") value=${value#\"}; value=${value%\"} ;;
        \'*\') value=${value#\'}; value=${value%\'} ;;
    esac
    [[ "$value" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || value=nfa
    printf '%s\n' "$value"
}

# CABLE_CHECK in /etc/nfa.conf, read as auth-guard.sh reads it: on unless a
# line switches it off. A file that is there and cannot be read counts as
# off; so does one line that says off among several, or says neither, and
# one that is locked for more than a second.
cable_check_enabled() {
    local program='{ name = $1; gsub(/^[ \t]*(export[ \t]+)?|[ \t]+$/, "", name) }
        name == "CABLE_CHECK" {
            value = tolower(substr($0, index($0, "=") + 1))
            sub(/[ \t]#.*$/, "", value)
            gsub(/^[ \t"\047]+|[ \t\r"\047]+$/, "", value)
            if (value !~ /^(true|1|yes|y|on)?$/) off = 1
        }
        END { exit off ? 1 : 0 }'
    [ -e "$NFA_CONFIG_FILE" ] || return 0
    [ -r "$NFA_CONFIG_FILE" ] || return 1
    if [ -e "$NFA_CONFIG_LOCK" ] && command -v flock >/dev/null 2>&1; then
        flock -s -w 1 "$NFA_CONFIG_LOCK" awk -F= "$program" "$NFA_CONFIG_FILE" 2>/dev/null
    else
        awk -F= "$program" "$NFA_CONFIG_FILE" 2>/dev/null
    fi
}

cable_check_json() {
    if cable_check_enabled; then
        printf 'true'
    else
        printf 'false'
    fi
}

# The Cable Check session that is handed out now, while it has long enough
# left; nothing otherwise.
current_cable_token() {
    local token="" expiry role now
    [ -r "$CABLE_TOKEN_FILE" ] || return 1
    IFS= read -r token < "$CABLE_TOKEN_FILE" || true
    valid_token "$token" && [ -f "$SESSIONS_DIR/$token" ] || return 1
    expiry=$(head -1 "$SESSIONS_DIR/$token" 2>/dev/null)
    role=$(sed -n '3p' "$SESSIONS_DIR/$token" 2>/dev/null)
    now=$(date +%s)
    [[ "$expiry" =~ ^[0-9]+$ ]] && [ "$role" = "$CABLE_ROLE" ] \
        && [ $((expiry - now)) -gt "$CABLE_RENEW_BEFORE" ] || return 1
    printf '%s\n' "$token"
}

open_cable_session() {
    local token tmp
    token=$(generate_token)
    valid_token "$token" || return 1
    printf '%s\n%s\n%s\n' "$(($(date +%s) + CABLE_TIMEOUT))" "$CABLE_USER" "$CABLE_ROLE" \
        > "$SESSIONS_DIR/$token" || return 1
    # The session is there before its name is: a reader of the name finds it.
    tmp=$(mktemp "$SESSIONS_DIR/.cable-token.XXXXXX" 2>/dev/null) || return 1
    if ! printf '%s\n' "$token" > "$tmp" || ! mv -f "$tmp" "$CABLE_TOKEN_FILE"; then
        rm -f "$tmp" "$SESSIONS_DIR/$token" 2>/dev/null
        return 1
    fi
    printf '%s\n' "$token"
}

get_user_record() {
    # From the environment: in a -v value awk reads "\145" as the letter e. A
    # name written that way signed in, and the session under it was not found
    # when the password was changed or the account deleted.
    # A list that was edited on Windows ends its lines, and so the role, with a \r.
    NFA_WANTED_USER="$1" awk -F: '$1 "" == ENVIRON["NFA_WANTED_USER"] { sub(/\r$/, ""); print; exit }' "$USERS_FILE" 2>/dev/null
}

acquire_users_read_lock() {
    if ! exec {USERS_READ_LOCK_FD}<>"$USERS_LOCK_FILE"; then
        return 1
    fi
    if ! flock -s "$USERS_READ_LOCK_FD"; then
        exec {USERS_READ_LOCK_FD}>&-
        USERS_READ_LOCK_FD=""
        return 1
    fi
}

release_users_read_lock() {
    [ -n "${USERS_READ_LOCK_FD:-}" ] || return 0
    flock -u "$USERS_READ_LOCK_FD" 2>/dev/null || true
    exec {USERS_READ_LOCK_FD}>&-
    USERS_READ_LOCK_FD=""
}

# Function to validate session
validate_session() {
    local token="$1"
    if ! valid_token "$token"; then
        return 1
    fi
    local session_file="$SESSIONS_DIR/$token"
    
    if [ -z "$token" ] || [ ! -f "$session_file" ]; then
        return 1
    fi
    
    local expiry=$(head -1 "$session_file")
    local now=$(date +%s)
    
    if ! [[ "$expiry" =~ ^[0-9]+$ ]] || [ "$now" -gt "$expiry" ]; then
        rm -f "$session_file"
        return 1
    fi
    # A delete racing with login can create a session just after the delete
    # cleanup scan. Revalidate account existence/role on every session use so
    # such a session can never authenticate.
    local session_user session_role current_record current_role
    session_user=$(sed -n '2p' "$session_file" 2>/dev/null)
    session_role=$(sed -n '3p' "$session_file" 2>/dev/null)
    # A Cable Check session belongs to no account. It counts while Cable
    # Check is on; switched off, it is left to expire.
    if [ "$session_role" = "$CABLE_ROLE" ]; then
        cable_check_enabled
        return
    fi
    current_record=$(get_user_record "$session_user")
    current_role=$(printf '%s' "$current_record" | cut -d':' -f3)
    if [ -z "$current_record" ] || [ "$session_role" != "$current_role" ]; then
        rm -f "$session_file"
        return 1
    fi
    
    return 0
}

# Function to get session info
get_session_info() {
    local token="$1"
    if ! valid_token "$token"; then
        return 1
    fi
    local session_file="$SESSIONS_DIR/$token"
    
    if [ -f "$session_file" ]; then
        tail -n +2 "$session_file"
    fi
}

# Function to verify user credentials
verify_credentials() {
    local username="$1"
    local password="$2"
    
    if [ ! -f "$USERS_FILE" ]; then
        return 1
    fi
    
    local user_record=$(get_user_record "$username")
    local stored_hash=$(echo "$user_record" | cut -d':' -f2)
    local input_hash=$(hash_password "$password")
    
    if [ -z "$stored_hash" ]; then
        return 1
    fi
    
    if [ "$stored_hash" = "$input_hash" ]; then
        return 0
    fi
    
    return 1
}

# Function to get user role
get_user_role() {
    local username="$1"
    get_user_record "$username" | cut -d':' -f3
}

# Clean expired sessions
clean_sessions() {
    local now=$(date +%s)
    for session_file in "$SESSIONS_DIR"/*; do
        if [ -f "$session_file" ]; then
            local expiry=$(head -1 "$session_file" 2>/dev/null)
            if [ -n "$expiry" ] && [ "$now" -gt "$expiry" ]; then
                rm -f "$session_file"
            fi
        fi
    done
}

# Clean sessions occasionally (1 in 10 requests)
if [ $((RANDOM % 10)) -eq 0 ]; then
    clean_sessions
fi

# Output JSON header
json_response() {
    echo "Content-Type: application/json"
    echo ""
    echo "$1"
}

# Handle actions
case "$ACTION" in
    login)
        USERNAME=$(get_post_param "username")
        PASSWORD=$(get_post_param "password")
        REMEMBER=$(get_post_param "remember")

        if ! acquire_users_read_lock; then
            json_response '{"success": false, "error": "Authentication database is unavailable"}'
            exit 0
        fi
        if [ ! -r "$USERS_FILE" ]; then
            # "Invalid username or password" sent the administrator after a password
            json_response '{"success": false, "error": "The server cannot read its list of users (/etc/nfa-users.conf). No password was checked."}'
            exit 0
        fi
        if verify_credentials "$USERNAME" "$PASSWORD"; then
            TOKEN=$(generate_token)
            ROLE=$(get_user_role "$USERNAME")
            
            if [ "$REMEMBER" = "true" ]; then
                EXPIRY=$(($(date +%s) + REMEMBER_TIMEOUT))
                COOKIE_EXPIRY="Max-Age=$REMEMBER_TIMEOUT;"
            else
                EXPIRY=$(($(date +%s) + SESSION_TIMEOUT))
                COOKIE_EXPIRY=""
            fi
            
            # Create session file (single write)
            if ! printf '%s\n%s\n%s\n' "$EXPIRY" "$USERNAME" "$ROLE" 2>/dev/null > "$SESSIONS_DIR/$TOKEN"; then
                # "Signed in" would be followed by the login page again
                release_users_read_lock
                rm -f "$SESSIONS_DIR/$TOKEN"
                json_response '{"success": false, "error": "The session could not be saved on the server. Is its disk full?"}'
                exit 0
            fi
            release_users_read_lock
            
            # Set cookie and return success
            USERNAME_JSON=$(printf '%s' "$USERNAME" | json_escape)
            ROLE_JSON=$(printf '%s' "$ROLE" | json_escape)
            NFA_HOSTNAME_JSON=$(get_nfa_hostname | json_escape)
            echo "Content-Type: application/json"
            write_session_cookie
            echo ""
            echo "{\"success\": true, \"username\": $USERNAME_JSON, \"role\": $ROLE_JSON, \"nfa_hostname\": $NFA_HOSTNAME_JSON}"
        else
            release_users_read_lock
            json_response '{"success": false, "error": "Invalid username or password"}'
        fi
        ;;
        
    cable)
        # Cable Check: no user name and no password. See the note at the top.
        if [ "$REQUEST_METHOD" != "POST" ]; then
            json_response '{"success": false, "error": "POST method required"}'
            exit 0
        fi
        if ! cable_check_enabled; then
            json_response '{"success": false, "error": "Cable Check is switched off on this NFA"}'
            exit 0
        fi
        TOKEN=$(current_cable_token) || TOKEN=$(open_cable_session) || TOKEN=""
        if ! valid_token "$TOKEN"; then
            json_response '{"success": false, "error": "Could not open a Cable Check session"}'
            exit 0
        fi
        # Kept until the browser closes, like a login without "Remember me".
        COOKIE_EXPIRY=""
        echo "Content-Type: application/json"
        write_session_cookie
        echo ""
        echo "{\"success\": true, \"role\": \"$CABLE_ROLE\"}"
        ;;

    logout)
        COOKIE_NAME=$(session_cookie_name)
        TOKEN=$(cookie_value "$COOKIE_NAME")
        # The Cable Check session is everybody's: leaving it takes the cookie
        # of this browser, not the session of the others.
        if valid_token "$TOKEN" \
                && [ "$(sed -n '3p' "$SESSIONS_DIR/$TOKEN" 2>/dev/null)" != "$CABLE_ROLE" ]; then
            rm -f "$SESSIONS_DIR/$TOKEN"
        fi
        # A session from before the cookie was named after the installation.
        # nfa_session is removed only where it holds a session of this NFA:
        # it may be the session of another NFA on this host.
        OLD_COOKIE=""
        if [ "$COOKIE_NAME" != "nfa_session" ]; then
            TOKEN=$(cookie_value nfa_session)
            if valid_token "$TOKEN" && [ -f "$SESSIONS_DIR/$TOKEN" ]; then
                rm -f "$SESSIONS_DIR/$TOKEN"
                OLD_COOKIE=nfa_session
            fi
        fi

        echo "Content-Type: application/json"
        # No Secure here: a browser replaces a cookie by name and path, so over
        # TLS this line removes the Secure session cookie as well.
        echo "Set-Cookie: $COOKIE_NAME=; Path=/; HttpOnly; Max-Age=0"
        if [ -n "$OLD_COOKIE" ]; then
            echo "Set-Cookie: $OLD_COOKIE=; Path=/; HttpOnly; Max-Age=0"
        fi
        echo ""
        echo '{"success": true}'
        ;;
        
    check)
        TOKEN=$(get_cookie)
        
        if validate_session "$TOKEN"; then
            INFO=$(get_session_info "$TOKEN")
            USERNAME=$(echo "$INFO" | head -1)
            ROLE=$(echo "$INFO" | tail -1)
            USERNAME_JSON=$(printf '%s' "$USERNAME" | json_escape)
            ROLE_JSON=$(printf '%s' "$ROLE" | json_escape)
            NFA_HOSTNAME_JSON=$(get_nfa_hostname | json_escape)
            json_response "{\"authenticated\": true, \"username\": $USERNAME_JSON, \"role\": $ROLE_JSON, \"nfa_hostname\": $NFA_HOSTNAME_JSON, \"cable_check\": $(cable_check_json)}"
        else
            # cable_check tells the login page whether to show its button.
            json_response "{\"authenticated\": false, \"cable_check\": $(cable_check_json)}"
        fi
        ;;
        
    change-password|change-own-password)
        TOKEN=$(get_cookie)
        
        if ! validate_session "$TOKEN"; then
            json_response '{"success": false, "error": "Not authenticated"}'
            exit 0
        fi
        
        INFO=$(get_session_info "$TOKEN")
        CURRENT_USER=$(echo "$INFO" | head -1)
        CURRENT_ROLE=$(echo "$INFO" | tail -1)
        
        # An admin changes any password, an account its own and only with the
        # one it has: a browser that was left open is not enough.
        if [ "$ACTION" = "change-own-password" ] && [ "$CURRENT_ROLE" != "$CABLE_ROLE" ]; then
            TARGET_USER="$CURRENT_USER"
            if ! acquire_users_read_lock; then
                json_response '{"success": false, "error": "Authentication database is unavailable"}'
                exit 0
            fi
            verify_credentials "$CURRENT_USER" "$(get_post_param "current_password")"
            VERIFIED=$?
            release_users_read_lock
            if [ "$VERIFIED" -ne 0 ]; then
                json_response '{"success": false, "error": "The current password is wrong"}'
                exit 0
            fi
        elif [ "$CURRENT_ROLE" = "admin" ]; then
            TARGET_USER=$(get_post_param "target_user")
        else
            json_response '{"success": false, "error": "Permission denied"}'
            exit 0
        fi
        
        NEW_PASSWORD=$(get_post_param "new_password")
        
        # Validate password length
        if [ ${#NEW_PASSWORD} -lt 6 ]; then
            json_response '{"success": false, "error": "Password must be at least 6 characters"}'
            exit 0
        fi
        
        # Hash new password
        NEW_HASH=$(hash_password "$NEW_PASSWORD")

        RESULT=$(auth_users_mutate change-password "$TARGET_USER" "$NEW_HASH")
        MUTATION_STATUS=$?

        # A password change must invalidate the target user's active sessions
        # (same sweep as delete-user). Only the session making the change is
        # kept, so a self change drops every OTHER session of that user: one
        # opened earlier with the old password does not stay valid.
        if [ "$MUTATION_STATUS" -eq 0 ]; then
            for session_file in "$SESSIONS_DIR"/*; do
                if [ -f "$session_file" ] && [ "$session_file" != "$SESSIONS_DIR/$TOKEN" ]; then
                    SESSION_USER=$(sed -n '2p' "$session_file" 2>/dev/null)
                    if [ "$SESSION_USER" = "$TARGET_USER" ]; then
                        rm -f "$session_file"
                    fi
                fi
            done
        fi

        json_response "$RESULT"
        ;;
    
    list-users)
        TOKEN=$(get_cookie)
        
        if ! validate_session "$TOKEN"; then
            json_response '{"success": false, "error": "Not authenticated"}'
            exit 0
        fi
        
        INFO=$(get_session_info "$TOKEN")
        CURRENT_ROLE=$(echo "$INFO" | tail -1)
        
        # Only admin can list users
        if [ "$CURRENT_ROLE" != "admin" ]; then
            json_response '{"success": false, "error": "Permission denied"}'
            exit 0
        fi
        
        # Build JSON array of users (exclude password hash)
        USERS_JSON="["
        FIRST=true
        while IFS=':' read -r username hash role; do
            if [ -n "${username%$'\r'}" ]; then
                if [ "$FIRST" = true ]; then
                    FIRST=false
                else
                    USERS_JSON="$USERS_JSON,"
                fi
                username_json=$(printf '%s' "$username" | json_escape)
                role_json=$(printf '%s' "${role%$'\r'}" | json_escape)
                # admin / admin and operator / operator come with every installation
                shipped=
                if [[ "$username" == admin || "$username" == operator ]] && [ "$hash" = "$(hash_password "$username")" ]; then
                    shipped=',"shipped_password":true'
                fi
                USERS_JSON="$USERS_JSON{\"username\":$username_json,\"role\":$role_json$shipped}"
            fi
        done < "$USERS_FILE"
        USERS_JSON="$USERS_JSON]"
        
        json_response "{\"success\": true, \"users\": $USERS_JSON}"
        ;;
    
    create-user)
        TOKEN=$(get_cookie)
        
        if ! validate_session "$TOKEN"; then
            json_response '{"success": false, "error": "Not authenticated"}'
            exit 0
        fi
        
        INFO=$(get_session_info "$TOKEN")
        CURRENT_ROLE=$(echo "$INFO" | tail -1)
        
        # Only admin can create users
        if [ "$CURRENT_ROLE" != "admin" ]; then
            json_response '{"success": false, "error": "Permission denied"}'
            exit 0
        fi
        
        NEW_USERNAME=$(get_post_param "username")
        NEW_PASSWORD=$(get_post_param "password")
        
        # Validate username (alphanumeric, 3-20 chars)
        if ! echo "$NEW_USERNAME" | grep -qE '^[a-zA-Z][a-zA-Z0-9_-]{2,19}$'; then
            json_response '{"success": false, "error": "Invalid username. Use 3-20 alphanumeric characters, starting with a letter."}'
            exit 0
        fi
        
        # Validate password length
        if [ ${#NEW_PASSWORD} -lt 6 ]; then
            json_response '{"success": false, "error": "Password must be at least 6 characters"}'
            exit 0
        fi
        
        # Hash password; the locked root-owned helper performs duplicate and
        # protected-admin checks against the post-lock snapshot.
        NEW_HASH=$(hash_password "$NEW_PASSWORD")
        RESULT=$(auth_users_mutate create-user "$NEW_USERNAME" "$NEW_HASH")
        json_response "$RESULT"
        ;;
    
    delete-user)
        TOKEN=$(get_cookie)
        
        if ! validate_session "$TOKEN"; then
            json_response '{"success": false, "error": "Not authenticated"}'
            exit 0
        fi
        
        INFO=$(get_session_info "$TOKEN")
        CURRENT_USER=$(echo "$INFO" | head -1)
        CURRENT_ROLE=$(echo "$INFO" | tail -1)
        
        # Only admin can delete users
        if [ "$CURRENT_ROLE" != "admin" ]; then
            json_response '{"success": false, "error": "Permission denied"}'
            exit 0
        fi
        
        TARGET_USER=$(get_post_param "username")
        
        # Cannot delete admin user
        if [ "$TARGET_USER" = "admin" ]; then
            json_response '{"success": false, "error": "Cannot delete admin user"}'
            exit 0
        fi
        
        # Cannot delete yourself
        if [ "$TARGET_USER" = "$CURRENT_USER" ]; then
            json_response '{"success": false, "error": "Cannot delete yourself"}'
            exit 0
        fi
        
        RESULT=$(auth_users_mutate delete-user "$TARGET_USER")
        MUTATION_STATUS=$?
        if [ "$MUTATION_STATUS" -ne 0 ]; then
            json_response "$RESULT"
            exit 0
        fi
        
        # Remove any active sessions for this user
        for session_file in "$SESSIONS_DIR"/*; do
            if [ -f "$session_file" ]; then
                SESSION_USER=$(sed -n '2p' "$session_file" 2>/dev/null)
                if [ "$SESSION_USER" = "$TARGET_USER" ]; then
                    rm -f "$session_file"
                fi
            fi
        done
        
        json_response "$RESULT"
        ;;
        
    *)
        json_response '{"error": "Unknown action"}'
        ;;
esac
