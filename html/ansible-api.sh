#!/usr/bin/env bash
# ansible-api.sh - Ansible Config Editor API
# Called by nginx fcgiwrap
#
# Actions:
#   - list: List all editable files (host_vars, group_vars, playbooks)
#   - read: Read a specific file
#   - write: Write to a specific file
#   - diff: Run ansible diff playbook
#   - deploy: Run ansible deploy playbook

export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"

# Admin-only guard (validates session, exits 401/403 if not admin)
source "$(dirname "$0")/auth-guard.sh"
require_admin

# Load config with fallback
if [[ -x /usr/local/bin/nfa-config ]]; then
    eval "$(/usr/local/bin/nfa-config 2>/dev/null)" || true
fi
NFA_DIR="${NFA_DIR:-$HOME/nfa}"

# EDITOR_ROOT: directory shown in Fabric Editor (falls back to ANSIBLE_DIR)
EDITOR_ROOT="${EDITOR_ROOT:-$ANSIBLE_DIR}"

# If neither EDITOR_ROOT nor ANSIBLE_DIR is usable, bail out
if { [[ "$EDITOR_ROOT" == "NoNe" ]] || [[ -z "$EDITOR_ROOT" ]]; } && \
   { [[ "$ANSIBLE_DIR" == "NoNe" ]] || [[ -z "$ANSIBLE_DIR" ]]; }; then
    echo "Content-Type: application/json"
    echo ""
    echo '{"success": false, "error": "Ansible not configured"}'
    exit 0
fi

# Normalize: if EDITOR_ROOT is NoNe but ANSIBLE_DIR is set, use ANSIBLE_DIR
[[ "$EDITOR_ROOT" == "NoNe" || -z "$EDITOR_ROOT" ]] && EDITOR_ROOT="$ANSIBLE_DIR"

# State of the web account, which has no home it can write in. Not in /tmp:
# any account of the server could be there first and leave settings for git
# and Ansible in it, which can name programs to run.
export ANSIBLE_HOME="/var/lib/nfa/ansible-www"
export HOME="$ANSIBLE_HOME"
mkdir -p "$ANSIBLE_HOME" 2>/dev/null || true
chmod 770 "$ANSIBLE_HOME" 2>/dev/null || true

# Share Fabric API's inventory lock for edits, git and Ansible jobs. Using
# separate locks lets the two editors overwrite each other or change inputs
# partway through a deploy when CGI requests run concurrently.
FABRIC_LOCK_DIR="${FABRIC_LOCK_DIR:-$(cd -- "$(dirname "$0")" && pwd)/.locks}"
FABRIC_LOCK_GROUP="${FABRIC_LOCK_GROUP:-www-data}"
if mkdir -p "$FABRIC_LOCK_DIR" 2>/dev/null; then
    chgrp "$FABRIC_LOCK_GROUP" "$FABRIC_LOCK_DIR" 2>/dev/null || true
    chmod 2770 "$FABRIC_LOCK_DIR" 2>/dev/null || true
fi
FABRIC_LOCK_FILE="${FABRIC_LOCK_FILE:-$FABRIC_LOCK_DIR/fabric-api.lock}"
if (umask 0007; : >>"$FABRIC_LOCK_FILE") 2>/dev/null; then
    chmod 660 "$FABRIC_LOCK_FILE" 2>/dev/null || true
fi

# Background deploy job state and single-runner lock for nv config apply.
# The detached worker inherits fd 9, retaining the shared inventory lock.
DEPLOY_STATE_DIR="$ANSIBLE_HOME/deploy-jobs"
DEPLOY_LOCK="$FABRIC_LOCK_FILE"
mkdir -p "$DEPLOY_STATE_DIR" 2>/dev/null || true
chmod 775 "$DEPLOY_STATE_DIR" 2>/dev/null || true

# Fix git directory permissions after git operations
fix_git_permissions() {
    if [ -d "$ANSIBLE_DIR/.git" ]; then
        # What this page wrote goes to the owner of the repository. Its group, which
        # may be the one of a team, and the files of everybody else stay as they are.
        local me owner
        me=$(id -un) owner=$(stat -c '%u' "$ANSIBLE_DIR/.git" 2>/dev/null)
        find "$ANSIBLE_DIR/.git" -user "$me" ! -type l -exec chmod g+rwX {} + 2>/dev/null || true
        sudo -n chown -hR --from="$me" "$owner" "$ANSIBLE_DIR/.git" 2>/dev/null || true
        # A folder that an account outside of its group makes loses the bit that hands the group on: what a
        # colleague writes in it next would have his own group, closed to the team
        [ ! -g "$ANSIBLE_DIR/.git" ] || find "$ANSIBLE_DIR/.git" -type d ! -perm -2000 -print0 2>/dev/null |
            xargs -0r sudo -n chmod g+s 2>/dev/null || true
        # Where the file system has no ACL, what somebody wrote in a shell is closed to a group of this account
        find "$ANSIBLE_DIR/.git" ! -type l \( -false $(printf -- '-o -gid %s ' $(id -G)) \) ! -perm -020 -print0 2>/dev/null |
            xargs -0r sudo -n chmod g+rwX 2>/dev/null || true
    fi
}

# Parse query string
parse_query() {
    local query="$QUERY_STRING"
    # Extract action
    ACTION=$(echo "$query" | sed -n 's/.*action=\([^&]*\).*/\1/p')
    # Extract file parameter
    FILE=$(echo "$query" | sed -n 's/.*file=\([^&]*\).*/\1/p' | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
    # Extract host parameter and URL-decode it
    HOST=$(echo "$query" | sed -n 's/.*host=\([^&]*\).*/\1/p')
    # URL decode (handle %2C for comma, etc.)
    HOST=$(echo "$HOST" | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
    # Extract async flag (diff/generate: run as a detached background job)
    ASYNC=$(echo "$query" | sed -n 's/.*async=\([^&]*\).*/\1/p')
}

# Output JSON response
json_response() {
    echo "Content-Type: application/json"
    echo "Access-Control-Allow-Origin: *"
    echo ""
    echo "$1"
}

# Acquire the shared single-runner lock (same lock held by deploy/diff/generate)
# before any working-tree/.git mutation, so file and git changes can never
# overlap a running deploy or each other. Emits the "locked" JSON response and
# returns 1 if the lock is busy. The lock is released when fd 9 closes on exit.
acquire_deploy_lock() {
    if ! exec 9>>"$DEPLOY_LOCK" 2>/dev/null; then
        json_response '{"success": false, "error": "Could not open config lock file"}'
        return 1
    fi
    if ! flock -n 9; then
        json_response '{"success": false, "locked": true, "error": "Another config edit, deploy, diff, or generate is already running. Try again shortly."}'
        return 1
    fi
    if [[ -f "$ANSIBLE_DIR/.nfa-write-journal.json" ]] &&
       ! python3 "$NFA_DIR/fabric_transactions.py" "$ANSIBLE_DIR" >&2; then
        json_response '{"success": false, "error": "Interrupted config write could not be recovered; inventory is locked for repair"}'
        return 1
    fi
    return 0
}

# Register ANSIBLE_DIR as a git safe.directory exactly once: --add appends a
# duplicate gitconfig line on every request, so check before adding.
ensure_safe_directory() {
    git config --global --get-all safe.directory 2>/dev/null | grep -Fxq -- "$ANSIBLE_DIR" || \
        git config --global --add safe.directory "$ANSIBLE_DIR" 2>/dev/null || true
}

# Restore mode+owner on files rewritten via mktemp+mv so web edits never
# downgrade repo files to the temp file's 0600 www-data. Preserves the target's
# prior mode/owner when it exists (with a 0644 read floor), else floors to 0644
# owned by the editor-root owner (mirroring fix_git_permissions).
restore_file_mode() {
    local tmp="$1" target="$2"
    local mode="" owner=""
    if [ -e "$target" ]; then
        mode=$(stat -c '%a' "$target" 2>/dev/null || stat -f '%Lp' "$target" 2>/dev/null)
        owner=$(stat -c '%U:%G' "$target" 2>/dev/null || stat -f '%Su:%Sg' "$target" 2>/dev/null)
    else
        local root_owner=$(stat -c '%U' "$EDITOR_ROOT" 2>/dev/null || stat -f '%Su' "$EDITOR_ROOT" 2>/dev/null)
        [ -n "$root_owner" ] && owner="$root_owner:www-data"
    fi
    [ -n "$mode" ] && chmod "$mode" "$tmp" 2>/dev/null
    # 0644 floor: never leave a web-written file unreadable to non-www-data.
    chmod u+rw,g+r,o+r "$tmp" 2>/dev/null || true
    [ -n "$owner" ] && sudo -n chown "$owner" "$tmp" 2>/dev/null
    return 0
}

# Security: validate file path is within allowed directories
validate_path() {
    local file="$1"
    local realpath=$(realpath -m "$EDITOR_ROOT/$file" 2>/dev/null)
    local editor_realpath=$(realpath "$EDITOR_ROOT" 2>/dev/null)
    
    # Check if path is within editor root directory.
    # Require exact match OR a child under root+'/' so siblings like
    # "<root>-backup" cannot pass a bare prefix comparison.
    if [[ -z "$realpath" ]] || [[ -z "$editor_realpath" ]]; then
        return 1
    fi
    if [[ "$realpath" != "$editor_realpath" ]] && [[ "$realpath" != "$editor_realpath"/* ]]; then
        return 1
    fi

    # Check the remaining rules against the RESOLVED path relative to the editor
    # root, so path-equivalent forms (./, a/../, //) cannot bypass the blocklist.
    local rel="${realpath#"$editor_realpath"/}"
    [[ "$realpath" == "$editor_realpath" ]] && rel=""

    # Block dangerous/binary file types
    if [[ "$rel" =~ \.(pyc|so|exe|dll|bin|class)$ ]]; then
        return 1
    fi

    # Block system files. .git in any capitalisation: a file system that
    # ignores case opens the repository internals as .GIT too.
    if [[ "$rel" =~ (^|/)\.[Gg][Ii][Tt](/|$) ]] || [[ "$rel" =~ ^\.vscode(/|$) ]] || [[ "$rel" =~ ^\.crossnote(/|$) ]] || [[ "$rel" =~ (^|/)__pycache__(/|$) ]]; then
        return 1
    fi
    
    return 0
}

# Translate an EDITOR_ROOT-relative path (what the page shows and sends) into
# the ANSIBLE_DIR-relative path git expects. Fails when the path is outside
# the Ansible repository. Only the directory is resolved: git tracks a symlink
# under its own name, not under the name of its target.
editor_to_repo_path() {
    local path="$EDITOR_ROOT/$1" abs repo
    case "${path##*/}" in
        ""|.|..) abs=$(realpath -m "$path" 2>/dev/null) ;;
        *) abs="$(realpath -m "${path%/*}" 2>/dev/null)/${path##*/}" ;;
    esac
    repo=$(realpath "$ANSIBLE_DIR" 2>/dev/null)
    [[ -n "$abs" && -n "$repo" && "$abs" == "$repo"/* ]] || return 1
    printf '%s\n' "${abs#"$repo"/}"
}

# Read paths (one per line, as git prints them) relative to the directory in
# $1, ANSIBLE_DIR when it is not given, and print them as a JSON array of
# EDITOR_ROOT-relative paths, the form the file tree uses. Files outside the
# editor root are left out.
repo_paths_to_editor_json() {
    REPO_REAL="$(realpath "${1:-$ANSIBLE_DIR}" 2>/dev/null)" EDITOR_REAL="$(realpath "$EDITOR_ROOT" 2>/dev/null)" python3 -c '
import json, os, sys
repo = os.environ.get("REPO_REAL", "")
root = os.environ.get("EDITOR_REAL", "") + "/"
out = []
for line in sys.stdin.buffer.read().decode("utf-8", errors="replace").splitlines():
    name = line.strip()
    if not name:
        continue
    full = repo + "/" + name
    if full.startswith(root):
        out.append(full[len(root):])
print(json.dumps(out))'
}

# List editable files
list_files() {
    # Find all files quickly using find with optimized options (no cache for fresh results)
    local files_json=""
    if [ -d "$EDITOR_ROOT" ]; then
        files_json=$(find "$EDITOR_ROOT" -type f \
            ! -path "*/.git/*" \
            ! -path "*/.vscode/*" \
            ! -path "*/.crossnote/*" \
            ! -path "*/__pycache__/*" \
            ! -path "*/.ansible/*" \
            ! -path "*/.ssh/*" \
            ! -path "*/.nfa-state/*" \
            ! -path "*/.cache/*" \
            ! -path "*/.local/*" \
            ! -name "*.pyc" \
            ! -name "*.swp" \
            ! -name "*.bak" \
            ! -name "*~" \
            ! -name ".bash_history" \
            ! -name ".sudo_as_admin_successful" \
            ! -name ".wget-hsts" \
            2>/dev/null | sed "s|^$EDITOR_ROOT/||" | sort | python3 -c 'import sys,json; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')
    else
        files_json="[]"
    fi
    
    # Get groups from inventory file (fallback: inventory.ini -> hosts)
    local groups=()
    local inventory_file=""
    if [ -f "$ANSIBLE_DIR/inventory/inventory.ini" ]; then
        inventory_file="$ANSIBLE_DIR/inventory/inventory.ini"
    elif [ -f "$ANSIBLE_DIR/inventory/hosts" ]; then
        inventory_file="$ANSIBLE_DIR/inventory/hosts"
    fi
    
    if [ -n "$inventory_file" ]; then
        while IFS= read -r line; do
            # Skip comments and empty lines
            if [[ "$line" =~ ^[[:space:]]*# ]] || [[ "$line" =~ ^[[:space:]]*$ ]]; then
                continue
            fi
            
            # Group header [groupname]
            if [[ "$line" =~ ^\[([^]]+)\] ]]; then
                current_group="${BASH_REMATCH[1]}"
                groups+=("$current_group")
            fi
        done < "$inventory_file"
    fi
    
    # Get individual hosts from host_vars directory
    local hosts=()
    if [ -d "$ANSIBLE_DIR/inventory/host_vars" ]; then
        while IFS= read -r -d '' file; do
            # Extract hostname from filename (without extension)
            local hostname=$(basename "$file")
            hostname="${hostname%.yaml}"
            hostname="${hostname%.yml}"
            hosts+=("$hostname")
        done < <(find "$ANSIBLE_DIR/inventory/host_vars" -maxdepth 1 -type f \( -name "*.yaml" -o -name "*.yml" \) -print0 2>/dev/null)
    fi
    
    # Build JSON for groups and hosts (files_json already built above with caching)
    local groups_json=$(printf '%s\n' "${groups[@]}" | sort -u | python3 -c 'import sys,json; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')
    local hosts_json=$(printf '%s\n' "${hosts[@]}" | sort -u | python3 -c 'import sys,json; print(json.dumps([l.strip() for l in sys.stdin if l.strip()]))')
    
    local is_docker="false"
    [ -f "/.dockerenv" ] && is_docker="true"
    
    json_response "{\"success\": true, \"files\": $files_json, \"groups\": $groups_json, \"hosts\": $hosts_json, \"is_docker\": $is_docker}"
}

# Read file
read_file() {
    local file="$1"
    
    if ! validate_path "$file"; then
        json_response '{"success": false, "error": "Invalid file path"}'
        return
    fi
    
    local full_path="$EDITOR_ROOT/$file"
    
    if [ ! -f "$full_path" ]; then
        json_response '{"success": false, "error": "File not found"}'
        return
    fi
    
    local payload
    payload=$(FULL_PATH="$full_path" python3 -c '
import hashlib, json, os
with open(os.environ["FULL_PATH"], "rb") as fh:
    raw = fh.read()
# A lossy decode would hand the editor replacement characters together with
# the revision of the real bytes, and the next save would write them back.
try:
    text = raw.decode("utf-8")
except UnicodeDecodeError:
    print(json.dumps({
        "success": False,
        "not_text": True,
        "error": "File is not valid UTF-8 text and cannot be opened in the editor (saving it would corrupt it)",
    }))
    raise SystemExit(0)
print(json.dumps({
    "success": True,
    "content": text,
    "revision": hashlib.sha256(raw).hexdigest(),
}))
' 2>/dev/null)
    if [ -n "$payload" ]; then
        json_response "$payload"
    else
        json_response '{"success": false, "error": "Failed to read file"}'
    fi
}

# Write file
write_file() {
    local file="$1"
    
    if ! validate_path "$file"; then
        json_response '{"success": false, "error": "Invalid file path"}'
        return
    fi
    
    local full_path="$EDITOR_ROOT/$file"

    # Working-tree mutation: must not overlap a running deploy/diff/generate or
    # another git/file mutation.
    if ! acquire_deploy_lock; then
        return
    fi

    # Extract the content, check optimistic revision under the lock, and write
    # straight to a same-directory temp file (exact bytes, no echo mangling).
    local tmp_file
    tmp_file=$(mktemp "${full_path}.XXXXXX.tmp" 2>/dev/null) || tmp_file="${full_path}.$$.tmp"

    local write_json
    write_json=$(EDITOR_TOP="$EDITOR_ROOT" FULL_PATH="$full_path" TMP_TARGET="$tmp_file" CONTENT_LENGTH="${CONTENT_LENGTH:-}" python3 -c '
import hashlib, json, os, sys

raw_len = os.environ.get("CONTENT_LENGTH", "").strip()
try:
    if raw_len.isdigit() and int(raw_len) > 0:
        body = sys.stdin.buffer.read(int(raw_len))
    else:
        body = sys.stdin.buffer.read()
    data = json.loads(body.decode("utf-8"))
except Exception:
    print(json.dumps({"status": "badjson"}))
    sys.exit(0)

if not isinstance(data, dict) or "content" not in data:
    print(json.dumps({"status": "nocontent"}))
    sys.exit(0)

expected_revision = data.get("expected_revision", None)
if expected_revision is not None and not isinstance(expected_revision, str):
    print(json.dumps({"status": "badrevision"}))
    sys.exit(0)
create_only = bool(data.get("create_only", False))
# A Fabric Editor tab left open across an NFA update can come from a version
# that renames with this write followed by a GET delete. That delete is
# refused, so both copies would stay. A page that deletes with POST says so
# with page_api.
if create_only and data.get("page_api") != 2:
    print(json.dumps({"status": "stalepage"}))
    sys.exit(0)

full_path = os.environ["FULL_PATH"]
exists = os.path.isfile(full_path)
# A directory is not an existing file, so it would pass create_only and an
# empty expected_revision, and the final mv would drop the temp file into it.
if os.path.isdir(full_path) or full_path.endswith("/"):
    print(json.dumps({"status": "isdir"}))
    sys.exit(0)
current_revision = ""
if exists:
    try:
        with open(full_path, "rb") as fh:
            current_revision = hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        print(json.dumps({"status": "readerr"}))
        sys.exit(0)

if create_only and exists:
    print(json.dumps({
        "status": "conflict",
        "current_revision": current_revision,
        "error": "File already exists on disk",
    }))
    sys.exit(0)

if expected_revision is not None and expected_revision != current_revision:
    print(json.dumps({
        "status": "conflict",
        "current_revision": current_revision,
        "error": "File was modified on disk since it was opened. Reload to review external changes before saving.",
    }))
    sys.exit(0)

content = data.get("content", "")
if content is None:
    content = ""
elif not isinstance(content, str):
    content = str(content)
encoded = content.encode("utf-8")
try:
    if create_only:
        # The new name can stand in a folder that is not there yet. Of the
        # folder leaf-01, leaf-01.yml and leaf-01.yaml Ansible reads the first
        # alone: the new one must not take the variables of that file away.
        above = os.path.dirname(os.path.normpath(full_path))
        name = ""
        while not os.path.isdir(above):
            above, name = os.path.split(above)
        if name and os.path.basename(above) in ("host_vars", "group_vars"):
            moved = os.path.normpath(os.path.join(os.environ["EDITOR_TOP"], str(data.get("renamed_from") or "")))
            for old in (name + ".yml", name + ".yaml", name + ".json"):
                if os.path.isfile(os.path.join(above, old)) and os.path.join(above, old) != moved:
                    print(json.dumps({"status": "hides", "error": (
                        "Not created: once there is a folder {1}/, Ansible reads nothing of {0} any more. "
                        "Write into {0}, or rename that file to {1}/{0} first").format(old, name)}))
                    sys.exit(0)
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
    with open(os.environ["TMP_TARGET"], "wb") as f:
        f.write(encoded)
except Exception:
    print(json.dumps({"status": "writeerr"}))
    sys.exit(0)
print(json.dumps({"status": "ok", "revision": hashlib.sha256(encoded).hexdigest()}))
' 2>/dev/null)

    local write_status
    write_status=$(WRITE_JSON="$write_json" python3 -c '
import json, os
try:
    print(json.loads(os.environ.get("WRITE_JSON", "")).get("status", "writeerr"))
except Exception:
    print("writeerr")
' 2>/dev/null)

    case "$write_status" in
        ok)
            ;;
        conflict)
            rm -f "$tmp_file" 2>/dev/null
            local conflict_resp
            conflict_resp=$(WRITE_JSON="$write_json" python3 -c '
import json, os
info = json.loads(os.environ["WRITE_JSON"])
print(json.dumps({
    "success": False,
    "conflict": True,
    "current_revision": info.get("current_revision", ""),
    "error": info.get("error", "File changed on disk"),
}))
' 2>/dev/null)
            if [ -n "$conflict_resp" ]; then
                json_response "$conflict_resp"
            else
                json_response '{"success": false, "conflict": true, "error": "File changed on disk"}'
            fi
            return
            ;;
        stalepage)
            # No "conflict" in the answer: a page of that age would report a
            # save conflict and hide this text.
            rm -f "$tmp_file" 2>/dev/null
            json_response '{"success": false, "stale_page": true, "error": "This page was loaded before NFA was updated and can no longer create or rename files. Nothing was changed. Copy any unsaved text, reload the page and try again."}'
            return
            ;;
        hides)
            json_response "$(WRITE_JSON="$write_json" python3 -c 'import json, os; print(json.dumps({"success": False, "error": json.loads(os.environ["WRITE_JSON"])["error"]}))')"
            return
            ;;
        badrevision)
            rm -f "$tmp_file" 2>/dev/null
            json_response '{"success": false, "error": "Invalid expected_revision"}'
            return
            ;;
        isdir)
            rm -f "$tmp_file" 2>/dev/null
            json_response '{"success": false, "error": "Path is a directory, not a file"}'
            return
            ;;
        nocontent|badjson)
            rm -f "$tmp_file" 2>/dev/null
            json_response '{"success": false, "error": "No content provided"}'
            return
            ;;
        *)
            rm -f "$tmp_file" 2>/dev/null
            json_response '{"success": false, "error": "Failed to write file"}'
            return
            ;;
    esac

    # Keep the target's prior mode/owner (0644 floor) instead of mktemp's 0600,
    # so the mv below does not downgrade the file for non-www-data users.
    restore_file_mode "$tmp_file" "$full_path"

    if mv -f "$tmp_file" "$full_path"; then
        local new_rev
        new_rev=$(WRITE_JSON="$write_json" python3 -c '
import json, os
print(json.loads(os.environ["WRITE_JSON"]).get("revision", ""))
' 2>/dev/null)
        json_response "{\"success\": true, \"message\": \"File saved successfully\", \"revision\": \"$new_rev\"}"
    else
        rm -f "$tmp_file" 2>/dev/null
        json_response '{"success": false, "error": "Failed to write file"}'
    fi
}

# Delete file
delete_file() {
    local file="$1"
    local expected_revision="${2:-}"
    
    if ! validate_path "$file"; then
        json_response '{"success": false, "error": "Invalid file path"}'
        return
    fi
    
    local full_path="$EDITOR_ROOT/$file"
    
    if [ ! -f "$full_path" ]; then
        json_response '{"success": false, "error": "File not found"}'
        return
    fi

    if [ -n "$expected_revision" ] && [[ ! "$expected_revision" =~ ^[0-9a-f]{64}$ ]]; then
        json_response '{"success": false, "error": "Invalid expected_revision"}'
        return
    fi

    # Working-tree mutation: must not overlap a running deploy/diff/generate.
    if ! acquire_deploy_lock; then
        return
    fi

    # Optional optimistic check (same revision as read/write), compared under
    # the lock: a rename deletes the old file only if it is still the content
    # that was copied to the new name.
    if [ -n "$expected_revision" ]; then
        local current_revision
        current_revision=$(FULL_PATH="$full_path" python3 -c '
import hashlib, os
with open(os.environ["FULL_PATH"], "rb") as fh:
    print(hashlib.sha256(fh.read()).hexdigest())
' 2>/dev/null)
        if [ "$current_revision" != "$expected_revision" ]; then
            json_response '{"success": false, "conflict": true, "error": "File was modified on disk since it was opened. Reload to review external changes first."}'
            return
        fi
    fi

    rm -f "$full_path" 2>/dev/null
    
    if [ $? -eq 0 ]; then
        json_response '{"success": true}'
    else
        json_response '{"success": false, "error": "Failed to delete file"}'
    fi
}

# Playbooks run as the account of NFA, as the nightly scan does: it has the key
# that Setup distributes, and the project works in its shell.
RUN_PLAYBOOK=(sudo -n -H -u "${NFA_USER:-nfa}" /usr/bin/bash "$NFA_DIR/run-playbook.sh" "$ANSIBLE_DIR")

# Before each of them: what the pages saved, a pull brought or, up to 0.1.82, a
# playbook made belongs to the web server. Nobody but its owner can give a file
# the mode that a playbook asks for.
hand_over_project() {
    local me
    me=$(id -un)
    if [ "$me" = root ]; then       # the container: to the owner of the project
        find "$ANSIBLE_DIR" -user 0 -exec chown -h --reference="$ANSIBLE_DIR" {} + 2>/dev/null
    else
        # The pages go on writing as a member of the group. Runs stay private,
        # and so does a file that the group may not even read.
        find "$ANSIBLE_DIR/backups" -mindepth 1 -maxdepth 1 -type d -user "$me" -exec chmod g-rwx {} + 2>/dev/null
        find "$ANSIBLE_DIR" -path "$ANSIBLE_DIR/backups/*" -prune -o -user "$me" \( -type d -o -type f -perm -040 \) \
            -exec chmod g+rwX {} + 2>/dev/null
        sudo -n chown -hR --from="$me" "${NFA_USER:-nfa}" "$ANSIBLE_DIR" 2>/dev/null
    fi
    return 0
}

# Start a detached ansible-playbook job (shared by deploy/diff/generate).
# Assumes the single-runner lock is already held on fd 9: the setsid child
# inherits that fd, so the lock stays held until the job exits. Emits the
# started/job_id JSON response; the caller polls action=deploy-status.
start_ansible_job() {
    local kind="$1" playbook="$2" limit="$3"
    local bounce_plan="${4:-}" bounce_file=""

    mkdir -p "$DEPLOY_STATE_DIR" 2>/dev/null || true

    # Sweep stale job logs (older than 1 day) so state does not grow unbounded.
    find "$DEPLOY_STATE_DIR" -maxdepth 1 -type f \( -name '*.log' -o -name '*.rc' -o -name '*.pid' -o -name '*.bounce.json' \) -mtime +1 -delete 2>/dev/null || true

    local job_id="$kind-$(date +%Y%m%d-%H%M%S)-$$"
    local log_file="$DEPLOY_STATE_DIR/$job_id.log"
    local rc_file="$DEPLOY_STATE_DIR/$job_id.rc"
    local pid_file="$DEPLOY_STATE_DIR/$job_id.pid"

    : > "$log_file" 2>/dev/null || {
        json_response '{"success": false, "error": "Cannot create job log"}'
        return
    }

    if [[ -n "$bounce_plan" ]]; then
        bounce_file="$DEPLOY_STATE_DIR/$job_id.bounce.json"
        if ! python3 "$NFA_DIR/migration_bounce.py" "$ANSIBLE_DIR" "$bounce_plan" "$limit" > "$bounce_file" 2> "$log_file"; then
            local error_json
            error_json=$(python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))' < "$log_file")
            rm -f "$bounce_file"
            json_response "{\"success\": false, \"error\": $error_json}"
            return
        fi
    fi

    hand_over_project
    # Detach: setsid + closed stdio so the job outlives this CGI request, the
    # nginx timeout and the browser tab. fd 9 (the lock) is intentionally left
    # open for the child so the single-runner lock is held until it exits.
    # The child records its own PID first so deploy-status can detect a job that
    # died without writing an rc. The rc is written to a temp file and mv'd into
    # place (atomic rename) so a poll can never read a half-written rc.
    # An empty limit runs the playbook unrestricted (generate for all hosts).
    setsid bash -c '
        # Store process generation alongside the PID so a reused PID cannot
        # keep an interrupted job alive. Legacy hosts can still use the lock.
        started=""
        if read -r proc_stat < "/proc/$$/stat" 2>/dev/null; then
            read -ra fields <<< "${proc_stat##*) }"
            started=${fields[19]:-}
        fi
        echo "$$ $started" > "$3" 2>/dev/null || exit 1
        "${@:4}" >> "$1" 2>&1
        rc=$?
        echo "$rc" > "$2.tmp"
        mv -f "$2.tmp" "$2"
        exit "$rc"
    ' _ "$log_file" "$rc_file" "$pid_file" \
        "${RUN_PLAYBOOK[@]}" "$playbook" "$limit" "$bounce_plan" <"${bounce_file:-/dev/null}" >/dev/null 2>&1 &

    json_response "{\"success\": true, \"started\": true, \"job_id\": \"$job_id\"}"
}

# Run ansible diff
run_diff() {
    local host="$1"

    if [ -z "$host" ]; then
        json_response '{"success": false, "error": "No host specified"}'
        return
    fi

    # Sanitize host name
    host=$(echo "$host" | tr -cd '[:alnum:]-_,.')

    cd "$ANSIBLE_DIR" || {
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    }

    # Single-runner lock: never run diff while a deploy/generate/diff is applying
    # config on the same switches. The lock is released when this fd closes (or,
    # for a detached job, when the job holding the inherited fd exits).
    if ! acquire_deploy_lock; then
        return
    fi

    # async=1: detached job on the shared deploy-jobs mechanism, so long
    # whole-fabric diffs survive the nginx read timeout. The synchronous path
    # below is kept for callers that have not migrated to submit-then-poll.
    if [ "$ASYNC" = "1" ]; then
        start_ansible_job "diff" "playbooks/diff_switch_configs.yaml" "$host,localhost"
        return
    fi

    # Run diff playbook (include localhost for summary play)
    local output
    hand_over_project
    output=$("${RUN_PLAYBOOK[@]}" playbooks/diff_switch_configs.yaml "$host,localhost" 2>&1 </dev/null)
    local exit_code=$?

    # Escape output for JSON
    local output_json=$(echo "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')

    # Only rc=0 is success. The playbook uses ignore_unreachable, so rc=2 means
    # real host task failures (rc=4=unreachable is already tolerated internally).
    if [ $exit_code -eq 0 ]; then
        json_response "{\"success\": true, \"output\": $output_json}"
    else
        json_response "{\"success\": false, \"output\": $output_json, \"error\": \"Diff failed with exit code $exit_code\"}"
    fi
}

# Run ansible deploy as a detached background job. Returns a job_id immediately;
# the frontend polls action=deploy-status to tail output and read the saved rc.
# This survives tab close and the nginx read timeout.
run_deploy() {
    local host="$1"

    if [ -z "$host" ]; then
        json_response '{"success": false, "error": "No host specified"}'
        return
    fi

    # Sanitize host name
    host=$(echo "$host" | tr -cd '[:alnum:]-_,.')

    if [ ! -d "$ANSIBLE_DIR" ]; then
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    fi

    # Single-runner lock: acquire it here so a concurrent request gets an
    # immediate "locked" response. The backgrounded job inherits this fd and
    # therefore keeps the lock held for its whole lifetime; the lock is released
    # only when the job exits and its inherited fd closes.
    if ! acquire_deploy_lock; then
        return
    fi

    start_ansible_job "deploy" "playbooks/deploy_switch_configs.yaml" "$host,localhost" "${BOUNCE_PLAN:-}"
}

# Poll a background job (deploy/diff/generate): tail its log and, once
# finished, report the saved exit code (only rc=0 is success). An optional
# offset=N query param makes the response carry only the log suffix past byte
# N plus the new total_len, so 2s polls do not resend the whole log; without
# it the full log is returned (old clients).
deploy_status() {
    local job_id="$1"
    local offset="$2"

    # Confine job id to the safe charset used when it is generated.
    job_id=$(echo "$job_id" | tr -cd '[:alnum:]-_.')
    offset=$(echo "$offset" | tr -cd '0-9')

    if [ -z "$job_id" ]; then
        json_response '{"success": false, "error": "No job id specified"}'
        return
    fi

    local log_file="$DEPLOY_STATE_DIR/$job_id.log"
    local rc_file="$DEPLOY_STATE_DIR/$job_id.rc"
    local pid_file="$DEPLOY_STATE_DIR/$job_id.pid"

    if [ ! -f "$log_file" ]; then
        json_response '{"success": false, "error": "Unknown or expired deploy job"}'
        return
    fi

    # Job kind from the id prefix, used in error text only.
    local kind
    case "$job_id" in
        diff-*) kind="Diff" ;;
        generate-*) kind="Generate" ;;
        *) kind="Deploy" ;;
    esac

    # Resolve the job state BEFORE reading the log, so the final (done) poll
    # can never miss bytes written just before the rc appeared.
    local rc=""
    local died=0
    if [ -f "$rc_file" ]; then
        rc=$(tr -cd '0-9' < "$rc_file")
        rc=${rc:-1}
    else
        # No rc yet: verify the recorded job process is still alive, otherwise a
        # crashed/OOM-killed/rebooted job would look "running" forever.
        local pid="" started="" proc_stat=""
        local -a fields
        if [ -f "$pid_file" ]; then
            read -r pid started < "$pid_file" || true
            [[ "$pid" =~ ^[1-9][0-9]*$ ]] || pid=""
        fi
        if [[ -n "$pid" && "$started" =~ ^[0-9]+$ && -r "/proc/$pid/stat" ]]; then
            if read -r proc_stat < "/proc/$pid/stat"; then
                read -ra fields <<< "${proc_stat##*) }"
                [ "${fields[19]:-}" = "$started" ] || died=1
            fi
        elif [ -n "$(find "$log_file" -mmin +2 -print 2>/dev/null)" ]; then
            # The detached launcher owns the project lock until it exits.
            # This also covers old single-field records after a reboot.
            if [ -n "${DEPLOY_LOCK:-}" ]; then
                if (exec 8>>"$DEPLOY_LOCK" && flock -n 8); then died=1; fi
            elif [ -z "$pid" ]; then
                died=1
            fi
        fi
        if [ "$died" -eq 1 ] || { [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; }; then
            # Re-check the rc once: the job may have written it between checks.
            if [ -f "$rc_file" ]; then
                died=0
                rc=$(tr -cd '0-9' < "$rc_file")
                rc=${rc:-1}
            else
                died=1
            fi
        fi
    fi

    local job_done=0
    if [ -n "$rc" ] || [ "$died" -eq 1 ]; then
        job_done=1
    fi

    # Read the log once; total_len derives from the bytes actually returned so
    # a log growing mid-read cannot desync the next poll. While the job runs,
    # an incomplete trailing UTF-8 sequence is held back (a poll can land
    # mid-character); the final poll flushes everything.
    local read_meta
    read_meta=$(LOG_FILE="$log_file" LOG_OFFSET="${offset:-0}" JOB_DONE="$job_done" python3 -c '
import sys, json, os
path = os.environ["LOG_FILE"]
offset = int(os.environ.get("LOG_OFFSET") or 0)
job_done = os.environ.get("JOB_DONE") == "1"
try:
    with open(path, "rb") as f:
        f.seek(offset)
        data = f.read()
except Exception:
    data = b""
end = len(data)
if not job_done and end > 0:
    for back in range(1, min(4, end) + 1):
        b = data[end - back]
        if b & 0xC0 == 0xC0:  # lead byte of a multibyte sequence
            seq_len = 2 if b & 0xE0 == 0xC0 else (3 if b & 0xF0 == 0xE0 else 4)
            if back < seq_len:
                end -= back
            break
        if b & 0x80 == 0:  # ASCII byte: nothing incomplete behind it
            break
print(offset + end)
print(json.dumps(data[:end].decode("utf-8", errors="replace")))
')
    local total_len output_json
    total_len=$(printf '%s\n' "$read_meta" | sed -n '1p')
    output_json=$(printf '%s\n' "$read_meta" | sed -n '2p')
    total_len=${total_len:-${offset:-0}}
    [ -n "$output_json" ] || output_json='""'

    if [ "$died" -eq 1 ]; then
        json_response "{\"success\": false, \"done\": true, \"exit_code\": 1, \"total_len\": $total_len, \"output\": $output_json, \"error\": \"$kind process died without writing a result\"}"
        return
    fi

    if [ -n "$rc" ]; then
        if [ "$rc" -eq 0 ] 2>/dev/null; then
            json_response "{\"success\": true, \"done\": true, \"exit_code\": $rc, \"total_len\": $total_len, \"output\": $output_json}"
        else
            json_response "{\"success\": false, \"done\": true, \"exit_code\": $rc, \"total_len\": $total_len, \"output\": $output_json, \"error\": \"$kind failed with exit code $rc\"}"
        fi
    else
        json_response "{\"success\": true, \"done\": false, \"running\": true, \"total_len\": $total_len, \"output\": $output_json}"
    fi
}

# Run ansible generate configs
run_generate() {
    local host="$1"
    
    cd "$ANSIBLE_DIR" || {
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    }

    # Single-runner lock shared with deploy/diff so generation cannot race a
    # concurrent nv config apply. Released when this fd closes (or, for a
    # detached job, when the job holding the inherited fd exits).
    if ! acquire_deploy_lock; then
        return
    fi

    # async=1: detached job on the shared deploy-jobs mechanism, so long
    # whole-fabric generates survive the nginx read timeout. The synchronous
    # path below is kept for callers that have not migrated to submit-then-poll.
    if [ "$ASYNC" = "1" ]; then
        if [ -n "$host" ] && [ "$host" != "all" ]; then
            host=$(echo "$host" | tr -cd '[:alnum:]-_,.')
            start_ansible_job "generate" "playbooks/generate_switch_nvue_yaml_configs.yaml" "$host,localhost"
        else
            start_ansible_job "generate" "playbooks/generate_switch_nvue_yaml_configs.yaml" ""
        fi
        return
    fi

    # Run generate playbook
    local output
    if [ -n "$host" ] && [ "$host" != "all" ]; then
        # Sanitize host name (include localhost for summary play)
        host=$(echo "$host" | tr -cd '[:alnum:]-_,.')
        host="$host,localhost"
    else
        host=""
    fi
    hand_over_project
    output=$("${RUN_PLAYBOOK[@]}" playbooks/generate_switch_nvue_yaml_configs.yaml "$host" 2>&1 </dev/null)
    local exit_code=$?

    # Escape output for JSON
    local output_json=$(echo "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
    
    if [ $exit_code -eq 0 ]; then
        json_response "{\"success\": true, \"output\": $output_json}"
    else
        json_response "{\"success\": false, \"output\": $output_json, \"error\": \"Generate failed with exit code $exit_code\"}"
    fi
}

# Git functions
git_commit_push() {
    local message="$1"
    
    if [ -z "$message" ]; then
        json_response '{"success": false, "error": "No commit message provided"}'
        return
    fi
    
    cd "$ANSIBLE_DIR" || {
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    }

    # Working-tree/.git mutation: must not overlap a running deploy/diff/generate.
    if ! acquire_deploy_lock; then
        return
    fi

    # Fix ownership and add safe directory
    export HOME="$ANSIBLE_HOME"
    git config --global user.email "ansible-editor@nfa.local" 2>/dev/null || true
    git config --global user.name "Ansible Editor" 2>/dev/null || true
    ensure_safe_directory
    
    # Stage only editor-managed paths (the EDITOR_ROOT subtree), never the whole
    # working tree, so unrelated changes elsewhere in the repo are not committed.
    local editor_rel left_out=""
    editor_rel=$(realpath -m --relative-to="$ANSIBLE_DIR" "$EDITOR_ROOT" 2>/dev/null)
    if [ -z "$editor_rel" ] || [ "$editor_rel" = "." ] || [[ "$editor_rel" == ..* ]]; then
        # EDITOR_ROOT is the repo root itself (or outside it): stage the repo tree.
        editor_rel=.
    fi
    # One file that is private to somebody else ended "git add" for all of them
    if ! left_out=$(git add -A --ignore-errors -- "$editor_rel" 2>&1); then
        left_out=$(printf '%s\n' "$left_out" | grep -E '^(error|fatal): ' | sort -u | head -n 20)
        left_out="git could not add everything:"$'\n'"${left_out:-git add failed}"
    else
        left_out=""
    fi

    # Check if there are changes to commit
    if git diff --cached --quiet; then
        # A prior commit may have succeeded while its push failed; retry pushing
        # any commits ahead of upstream instead of reporting a clean no-op.
        local upstream_ref ahead_count=0
        upstream_ref=$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || true)
        if [ -n "$upstream_ref" ]; then
            ahead_count=$(git rev-list --count "${upstream_ref}..HEAD" 2>/dev/null || echo 0)
        fi
        if [[ "$ahead_count" =~ ^[0-9]+$ ]] && (( ahead_count > 0 )); then
            local push_output push_code summary output_json
            push_output=$(git push 2>&1)
            push_code=$?
            fix_git_permissions
            summary="Pushed ${ahead_count} pending commit(s)"
            [ $push_code -eq 0 ] || summary="${ahead_count} commit(s) could not be pushed"
            if [ -n "$push_output" ]; then
                summary="$summary"$'\n'"$push_output"
            fi
            [ -z "$left_out" ] || summary="$summary"$'\n'"$left_out"
            output_json=$(printf '%s\n' "$summary" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
            if [ $push_code -eq 0 ]; then
                json_response "{\"success\": true, \"output\": $output_json}"
            else
                json_response "{\"success\": false, \"output\": $output_json, \"error\": \"Push failed\"}"
            fi
            return
        fi
        if [ -n "$left_out" ]; then
            json_response "{\"success\": false, \"error\": \"Nothing committed\", \"output\": $(printf '%s' "$left_out" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')}"
        else
            json_response '{"success": true, "output": "Nothing to commit - working tree clean"}'
        fi
        return
    fi
    
    # Commit and push
    local output
    output=$(git commit -m "$message" 2>&1)
    local commit_code=$?
    [ -z "$left_out" ] || output="$output"$'\n'"$left_out"
    
    if [ $commit_code -eq 0 ]; then
        # Fix git permissions after commit
        fix_git_permissions
        
        # Try to push
        local push_output
        push_output=$(git push 2>&1)
        local push_code=$?
        # Join with a real newline (echo -e would mangle backslashes in git output)
        output="$output"$'\n'"$push_output"

        # Fix git permissions after push
        fix_git_permissions

        if [ $push_code -eq 0 ]; then
            local output_json=$(printf '%s\n' "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
            json_response "{\"success\": true, \"output\": $output_json}"
        else
            local output_json=$(printf '%s\n' "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
            json_response "{\"success\": false, \"output\": $output_json, \"error\": \"Push failed\"}"
        fi
    else
        local output_json=$(echo "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
        json_response "{\"success\": false, \"output\": $output_json, \"error\": \"Commit failed\"}"
    fi
}

git_pull() {
    cd "$ANSIBLE_DIR" || {
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    }
    
    export GIT_CONFIG_GLOBAL="$ANSIBLE_HOME/gitconfig"
    ensure_safe_directory

    # Working-tree/.git mutation: must not overlap a running deploy/diff/generate.
    if ! acquire_deploy_lock; then
        return
    fi

    # A merge or rebase left unfinished by someone working in a shell is not
    # ours to cancel.
    local merge_in_progress=0 rebase_in_progress=0 git_dir
    git rev-parse -q --verify MERGE_HEAD >/dev/null 2>&1 && merge_in_progress=1
    git_dir=$(git rev-parse --git-dir 2>/dev/null)
    { [ -d "$git_dir/rebase-merge" ] || [ -d "$git_dir/rebase-apply" ]; } && rebase_in_progress=1

    # Name the strategy and the committer only where nothing is configured:
    # with neither, git refuses to pull once local and remote history diverge
    # (after a rejected push). Given on the command line they would override
    # pull.rebase, pull.ff=only and the identity set for the repository.
    local -a pull_identity=() pull_options=(--no-edit)
    local pull_branch
    pull_branch=$(git symbolic-ref -q --short HEAD 2>/dev/null)
    if [ -z "$(git config --get pull.rebase 2>/dev/null)" ] && \
       [ -z "$(git config --get pull.ff 2>/dev/null)" ] && \
       { [ -z "$pull_branch" ] || [ -z "$(git config --get "branch.$pull_branch.rebase" 2>/dev/null)" ]; }; then
        pull_options+=(--no-rebase)
    fi
    [ -n "$(git config --get user.name 2>/dev/null)" ] || pull_identity+=(-c user.name="Ansible Editor")
    [ -n "$(git config --get user.email 2>/dev/null)" ] || pull_identity+=(-c user.email="ansible-editor@nfa.local")

    # Autostash is switched off: with rebase.autoStash or merge.autoStash git
    # stashes a saved, uncommitted edit, pulls and puts the edit back. When
    # that last step conflicts git still exits 0, the file keeps conflict
    # markers and no merge or rebase is left to cancel. Without it git refuses
    # such a pull itself and changes nothing. Given as configuration because a
    # merging pull accepts --no-autostash only from git 2.27 on.
    local output
    output=$(git -c rebase.autoStash=false -c merge.autoStash=false "${pull_identity[@]}" pull "${pull_options[@]}" 2>&1)
    local exit_code=$?

    if [ $exit_code -ne 0 ] && [ $rebase_in_progress -eq 0 ] && \
       { [ -d "$git_dir/rebase-merge" ] || [ -d "$git_dir/rebase-apply" ]; }; then
        # The repository is set to rebase and the rebase stopped: cancel it so
        # no conflict markers stay in files that Ansible renders into switch
        # configs, and so that HEAD is back on the branch. Checked before the
        # merge below: a rebase that recreates a merge commit
        # (pull.rebase=merges) stops with MERGE_HEAD set as well.
        local conflicted
        conflicted=$(git -c core.quotePath=false diff --name-only --diff-filter=U 2>/dev/null)
        if git rebase --abort >/dev/null 2>&1; then
            if [ -n "$conflicted" ]; then
                output="Pull stopped: local commits and remote changes modify the same lines in:"$'\n'"$conflicted"$'\n'"The rebase was cancelled and no file was changed. Resolve it from a shell in the Ansible directory (git pull, fix the conflicts, git rebase --continue), then use Commit to push."
            else
                output="$output"$'\n'"The rebase was cancelled and no file was changed."
            fi
        fi
    elif [ $exit_code -ne 0 ] && [ $merge_in_progress -eq 0 ] && \
       git rev-parse -q --verify MERGE_HEAD >/dev/null 2>&1; then
        # Unfinished merge: cancel it so no conflict markers stay in files
        # that Ansible renders into switch configs.
        local conflicted
        conflicted=$(git -c core.quotePath=false diff --name-only --diff-filter=U 2>/dev/null)
        if git merge --abort >/dev/null 2>&1; then
            if [ -n "$conflicted" ]; then
                # A plain "git pull" refuses diverged history unless told how
                # to reconcile it, so the command to run names the strategy.
                output="Pull stopped: local commits and remote changes modify the same lines in:"$'\n'"$conflicted"$'\n'"The merge was cancelled and no file was changed. Resolve it from a shell in the Ansible directory (git pull --no-rebase, fix the conflicts, git commit), then use Commit to push."
            else
                # No conflict: the merge commit itself failed (a commit hook,
                # signing). git's own output says why.
                output="$output"$'\n'"The merge was cancelled and no file was changed."
            fi
        fi
    fi

    # Fix git permissions after pull
    fix_git_permissions

    local output_json=$(echo "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')

    if [ $exit_code -eq 0 ]; then
        json_response "{\"success\": true, \"output\": $output_json}"
    else
        json_response "{\"success\": false, \"output\": $output_json, \"error\": \"Git pull failed\"}"
    fi
}

git_status() {
    cd "$ANSIBLE_DIR" || {
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    }

    export GIT_CONFIG_GLOBAL="$ANSIBLE_HOME/gitconfig"
    ensure_safe_directory

    # Capture stderr separately and honor the exit status, so git failures
    # ("not a git repository", dubious ownership) surface as success:false
    # instead of being folded into output and read as a clean tree.
    local err_file="$ANSIBLE_HOME/git-status-err.$$"
    local output
    output=$(git status 2>"$err_file")
    local exit_code=$?
    local errors
    errors=$(cat "$err_file" 2>/dev/null)
    rm -f "$err_file" 2>/dev/null

    local output_json=$(echo "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')

    if [ $exit_code -eq 0 ]; then
        json_response "{\"success\": true, \"output\": $output_json}"
    else
        local error_json=$(echo "$errors" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
        json_response "{\"success\": false, \"output\": $output_json, \"error\": $error_json}"
    fi
}

git_log() {
    cd "$ANSIBLE_DIR" || {
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    }
    
    export GIT_CONFIG_GLOBAL="$ANSIBLE_HOME/gitconfig"
    ensure_safe_directory

    local output
    # Pretty format with fixed widths: hash | date | relative time | author | message
    output=$(git --no-pager log --graph --decorate=no --date=format:'%Y-%m-%d %H:%M' --pretty=format:'%<(8,trunc)%h │ %<(16)%ad │ %<(14)%cr │ %<(12,trunc)%an │ %s' -n 30 2>&1)
    local output_json=$(echo "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')

    json_response "{\"success\": true, \"output\": $output_json}"
}

git_diff() {
    cd "$ANSIBLE_DIR" || {
        json_response '{"success": false, "error": "Cannot access ansible directory"}'
        return
    }
    
    export GIT_CONFIG_GLOBAL="$ANSIBLE_HOME/gitconfig"
    ensure_safe_directory

    local output
    output=$(git diff 2>&1)
    local output_json=$(echo "$output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')

    json_response "{\"success\": true, \"output\": $output_json}"
}

# Main
parse_query

# State-changing actions are POST only: a GET can be issued by an image, a link
# or a prefetch in any page of this site and would run in the admin's session.
case "$ACTION" in
    write|delete|generate|diff|deploy|git-commit|git-pull|git-reset|git-reset-file)
        if [ "$REQUEST_METHOD" != "POST" ]; then
            echo "Status: 405 Method Not Allowed"
            echo "Allow: POST"
            json_response '{"success": false, "stale_page": true, "error": "POST required. Nothing was changed. If you used a button in an NFA page, that page was loaded before NFA was updated: copy any unsaved text, reload the page and try again."}'
            exit 0
        fi
        ;;
esac

# Large host lists overflow the URL length limit: diff/deploy/generate also
# accept the same comma-joined list via a POST body of JSON {"host": "..."}.
# The action stays in the query string, and a host query param still wins.
BOUNCE_PLAN=""
if [ "$REQUEST_METHOD" = "POST" ]; then
    case "$ACTION" in
        diff|deploy|generate)
            if [ -n "$CONTENT_LENGTH" ] && [ "$CONTENT_LENGTH" -gt 0 ] 2>/dev/null; then
                POST_DATA=$(dd bs=4096 count=$(( (CONTENT_LENGTH + 4095) / 4096 )) iflag=fullblock 2>/dev/null | head -c "$CONTENT_LENGTH")
                BODY_HOST=$(printf '%s' "$POST_DATA" | python3 -c '
import sys, json
try:
    data = json.load(sys.stdin)
except Exception:
    data = {}
host = data.get("host", "") if isinstance(data, dict) else ""
print(host if isinstance(host, str) else "")')
                [[ -n "$HOST" ]] || HOST="$BODY_HOST"
                if [[ "$ACTION" == "deploy" ]]; then
                    BOUNCE_PLAN=$(printf '%s' "$POST_DATA" | python3 -c '
import sys, json, re
data = json.load(sys.stdin)
plan = data.get("bounce_plan", "")
if not isinstance(plan, str) or (plan and not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", plan)):
    sys.exit(1)
print(plan)') || {
                        json_response '{"success": false, "error": "Invalid migration bounce plan"}'
                        exit 0
                    }
                fi
            fi
            ;;
    esac
fi

# Get commit message from POST data if present
if [ "$ACTION" = "git-commit" ]; then
    if [[ "${CONTENT_LENGTH:-}" =~ ^[0-9]+$ ]] && (( CONTENT_LENGTH > 0 )); then
        POST_DATA=$(dd bs=4096 count=$(( (CONTENT_LENGTH + 4095) / 4096 )) iflag=fullblock 2>/dev/null | head -c "$CONTENT_LENGTH")
        MESSAGE=$(echo "$POST_DATA" | sed -n 's/.*message=\([^&]*\).*/\1/p' | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
    fi
fi

case "$ACTION" in
    list)
        list_files
        ;;
    read)
        read_file "$FILE"
        ;;
    write)
        write_file "$FILE"
        ;;
    delete)
        EXPECTED_REVISION=$(echo "$QUERY_STRING" | sed -n 's/.*expected_revision=\([^&]*\).*/\1/p')
        delete_file "$FILE" "$EXPECTED_REVISION"
        ;;
    generate)
        run_generate "$HOST"
        ;;
    diff)
        run_diff "$HOST"
        ;;
    deploy)
        run_deploy "$HOST"
        ;;
    deploy-status)
        JOB_ID=$(echo "$QUERY_STRING" | sed -n 's/.*job=\([^&]*\).*/\1/p' | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
        OFFSET=$(echo "$QUERY_STRING" | sed -n 's/.*offset=\([^&]*\).*/\1/p')
        deploy_status "$JOB_ID" "$OFFSET"
        ;;
    git-commit)
        git_commit_push "$MESSAGE"
        ;;
    git-pull)
        git_pull
        ;;
    git-status)
        git_status
        ;;
    git-log)
        git_log
        ;;
    git-diff)
        git_diff
        ;;
    git-reset)
        cd "$ANSIBLE_DIR" || { json_response '{"success": false, "error": "Cannot access ansible directory"}'; exit 0; }
        ensure_safe_directory

        # Working-tree mutation: must not overlap a running deploy/diff/generate.
        acquire_deploy_lock || exit 0

        # A merge, rebase, cherry-pick or revert left unfinished in a shell
        # has its result only in the index and the working tree. Resetting
        # those keeps the operation open with HEAD's content, and the next
        # Commit would conclude a merge without the other side's changes and
        # push that.
        git_dir=$(git rev-parse --git-dir 2>/dev/null)
        unfinished=""
        [ -e "$git_dir/MERGE_HEAD" ] && unfinished="merge"
        [ -e "$git_dir/CHERRY_PICK_HEAD" ] && unfinished="cherry-pick"
        [ -e "$git_dir/REVERT_HEAD" ] && unfinished="revert"
        { [ -d "$git_dir/rebase-merge" ] || [ -d "$git_dir/rebase-apply" ]; } && unfinished="rebase"
        [ -e "$git_dir/rebase-apply/applying" ] && unfinished="am"
        if [ -n "$git_dir" ] && [ -n "$unfinished" ]; then
            json_response "{\"success\": false, \"error\": \"A git $unfinished started outside the editor is still in progress in the Ansible directory. Finish it (git $unfinished --continue) or cancel it (git $unfinished --abort) from a shell, then reset.\"}"
            exit 0
        fi

        # Discard uncommitted changes only within the editor-managed subtree
        # (like git-commit staging), never the whole repo working tree.
        editor_rel=$(realpath -m --relative-to="$ANSIBLE_DIR" "$EDITOR_ROOT" 2>/dev/null)
        if [ -z "$editor_rel" ] || [ "$editor_rel" = "." ] || [[ "$editor_rel" == ..* ]]; then
            # EDITOR_ROOT is the repo root itself (or outside it): reset the repo tree.
            editor_rel="."
        fi
        # Unstage first: "git checkout -- <path>" restores from the index, so
        # staged edits, staged deletions and staged new files would survive it.
        # With nothing tracked below the path there is nothing to restore, and
        # checkout would fail on the pathspec.
        output=$(git reset -q -- "$editor_rel" 2>&1) && \
            { [ -z "$(git ls-files -- "$editor_rel" 2>/dev/null | head -n 1)" ] ||
              output=$(git checkout -- "$editor_rel" ':(exclude)backups' 2>&1); }     # runs are private, and no edit
        reset_code=$?
        # Files that were never committed are kept (deleting them cannot be
        # undone) and reported, so the result does not claim a clean tree.
        untracked=$(git -c core.quotePath=false ls-files --others --exclude-standard -- "$editor_rel" 2>/dev/null)
        
        # Fix git permissions after reset
        fix_git_permissions
        
        if [ $reset_code -eq 0 ] && [ -z "$untracked" ]; then
            json_response '{"success": true, "output": "All uncommitted changes have been discarded."}'
        elif [ $reset_code -eq 0 ]; then
            reset_json=$(printf '%s\n' "$untracked" | repo_paths_to_editor_json | UNTRACKED="$untracked" python3 -c '
import json, os, sys
# An editor root that does not contain the repository has no tree path for
# these files: fall back to the names git prints.
files = json.load(sys.stdin) or os.environ["UNTRACKED"].splitlines()
# Not every kept file can be deleted in the editor: the file list leaves out
# backup and cache files, the tree hides some root folders and binary types
# are refused. The last line must not promise it for those.
print(json.dumps({
    "success": True,
    "untracked": files,
    "output": "Changes to committed files have been discarded.\n"
              + str(len(files)) + " new file(s) that were never committed were kept:\n"
              + "".join("  " + name + "\n" for name in files)
              + "Delete them in the editor if they are not wanted (a file the editor does not show has to be removed from a shell).",
}))' 2>/dev/null)
            [ -n "$reset_json" ] || reset_json='{"success": true, "output": "Changes to committed files have been discarded. New files that were never committed were kept."}'
            json_response "$reset_json"
        else
            # git stderr can be multi-line: encode it, never interpolate raw
            error_json=$(printf '%s' "Failed to reset: $output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
            json_response "{\"success\": false, \"error\": $error_json}"
        fi
        ;;
    git-reset-file)
        # Reset single file to last commit
        FILE=$(echo "$QUERY_STRING" | sed -n 's/.*file=\([^&]*\).*/\1/p' | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
        
        if [ -z "$FILE" ]; then
            json_response '{"success": false, "error": "No file specified"}'
            exit 0
        fi

        # The editor sends the path its file tree shows (EDITOR_ROOT-relative).
        # A page without a file tree names the file relative to ANSIBLE_DIR and
        # says so with base=ansible; express that in editor terms first.
        if [[ "$QUERY_STRING" =~ (^|&)base=ansible(&|$) ]]; then
            FILE=$(realpath -m -s --relative-to="$(realpath "$EDITOR_ROOT" 2>/dev/null)" "$(realpath "$ANSIBLE_DIR" 2>/dev/null)/$FILE" 2>/dev/null)
        fi

        # Confine the reset target within EDITOR_ROOT with the editor path
        # rules that read and write use (traversal and .git internals are
        # rejected).
        if ! validate_path "$FILE"; then
            json_response '{"success": false, "error": "Invalid file path"}'
            exit 0
        fi

        cd "$ANSIBLE_DIR" || { json_response '{"success": false, "error": "Cannot access ansible directory"}'; exit 0; }
        ensure_safe_directory

        # git needs the path relative to the repository, which is not the
        # editor root in every layout.
        if ! FILE=$(editor_to_repo_path "$FILE"); then
            json_response '{"success": false, "error": "File is outside the Ansible repository"}'
            exit 0
        fi

        # Working-tree mutation: must not overlap a running deploy/diff/generate.
        acquire_deploy_lock || exit 0

        # The argument is one path, never a pathspec: globs and pathspec magic
        # are taken literally, and it has to name exactly one tracked file (a
        # directory would reset every file below it). -z: without it git
        # prints a name with a double quote or a backslash in quoted form.
        if [ "$(git --literal-pathspecs ls-files -z -- "$FILE" 2>/dev/null | tr '\0' '\n' | sort -u)" != "$FILE" ]; then
            # File not tracked, check if it's a new file
            if [ -d "$FILE" ]; then
                json_response '{"success": false, "error": "Not a file: only a single file can be reset"}'
            elif [ -f "$FILE" ]; then
                json_response '{"success": false, "error": "File is not tracked by git (new file)"}'
            else
                json_response '{"success": false, "error": "File not found"}'
            fi
            exit 0
        fi
        
        # Reset single file
        output=$(git --literal-pathspecs checkout HEAD -- "$FILE" 2>&1)
        reset_code=$?
        
        # Fix git permissions after reset
        fix_git_permissions
        
        if [ $reset_code -eq 0 ]; then
            json_response '{"success": true, "output": "File reset to last commit."}'
        else
            # git stderr can be multi-line: encode it, never interpolate raw
            error_json=$(printf '%s' "Failed to reset file: $output" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace")))')
            json_response "{\"success\": false, \"error\": $error_json}"
        fi
        ;;
    grep)
        # Search in specified path (default: inventory) - like mgrep
        QUERY=$(echo "$QUERY_STRING" | sed -n 's/.*query=\([^&]*\).*/\1/p' | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
        SEARCH_PATH=$(echo "$QUERY_STRING" | sed -n 's/.*path=\([^&]*\).*/\1/p' | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")
        if [ -z "$SEARCH_PATH" ]; then
            # Default: the Ansible inventory, wherever it sits under the editor root.
            SEARCH_PATH="inventory"
            if [ -n "$ANSIBLE_DIR" ] && [ "$ANSIBLE_DIR" != "NoNe" ]; then
                SEARCH_PATH=$(realpath -m --relative-to="$EDITOR_ROOT" "$ANSIBLE_DIR/inventory" 2>/dev/null) || SEARCH_PATH="inventory"
            fi
        fi

        if [ -z "$QUERY" ]; then
            json_response '{"success": false, "error": "No search query provided"}'
            exit 0
        fi

        # Confine the search path within EDITOR_ROOT (blocks traversal/absolute paths).
        if ! validate_path "$SEARCH_PATH"; then
            json_response '{"success": false, "error": "Invalid search path"}'
            exit 0
        fi

        cd "$EDITOR_ROOT" || { json_response '{"success": false, "error": "Cannot access editor directory"}'; exit 0; }

        # Resolve the search path to its in-root normalized location and grep it
        # relative to the root, so an absolute/traversal SEARCH_PATH cannot escape.
        EDITOR_REALPATH=$(realpath "$EDITOR_ROOT" 2>/dev/null)
        SEARCH_REALPATH=$(realpath -m "$EDITOR_ROOT/$SEARCH_PATH" 2>/dev/null)
        if [[ "$SEARCH_REALPATH" == "$EDITOR_REALPATH" ]]; then
            REL_SEARCH_PATH="."
        else
            REL_SEARCH_PATH="${SEARCH_REALPATH#"$EDITOR_REALPATH"/}"
        fi

        # grep reports a missing path on stderr only, which would read as
        # "no matches".
        if [ ! -e "$SEARCH_REALPATH" ]; then
            json_response '{"success": false, "error": "Search path not found"}'
            exit 0
        fi

        # Run grep like mgrep and properly preserve ANSI escape sequences via Python
        export GREP_QUERY="$QUERY"
        export GREP_PATH="$REL_SEARCH_PATH"
        
        # Output headers first (like json_response does)
        echo "Content-Type: application/json"
        echo "Access-Control-Allow-Origin: *"
        echo ""
        
        python3 << 'PYEOF'
import subprocess
import json
import os

query = os.environ.get('GREP_QUERY', '')
path = os.environ.get('GREP_PATH', 'inventory')

result = subprocess.run(
    ['grep', '-rnIi', '--color=always', '--exclude-dir=.git', '--', query, path],
    capture_output=True,
    text=True
)
output = result.stdout
# grep exits 0 (matches), 1 (no match) or 2 (bad pattern, unreadable file).
# A failure that printed nothing would otherwise read as "no matches".
if result.returncode > 1 and not output.strip():
    reason = (result.stderr or '').strip().split('\n')[0]
    if reason.startswith('grep: '):
        reason = reason[len('grep: '):]
    if not reason:
        reason = 'grep exited with status %d' % result.returncode
    print(json.dumps({'success': False, 'error': 'Search failed: ' + reason}))
    raise SystemExit(0)
# Limit to 100 lines
lines = output.split('\n')[:100]
output = '\n'.join(lines)
print(json.dumps({'success': True, 'output': output}))
PYEOF
        ;;
    get-modified-devices)
        # Get list of modified device hostnames from git diff
        cd "$ANSIBLE_DIR" || { json_response '{"success": false, "error": "Cannot access ansible directory"}'; exit 0; }
        ensure_safe_directory

        # A git failure (not a repository, dubious ownership, corrupt index)
        # is reported as success:false, as git-status does: an empty list
        # would be read as "no device has uncommitted changes".
        git_err_file="$ANSIBLE_HOME/git-modified-err.$$"
        git_failed=0
        git_no_worktree=0
        if git rev-parse --is-inside-work-tree >/dev/null 2>"$git_err_file"; then
            { modified_raw=$(git diff --name-only 2>"$git_err_file") &&
              staged_raw=$(git diff --cached --name-only 2>"$git_err_file") &&
              untracked_raw=$(git ls-files --others --exclude-standard 2>"$git_err_file"); } || git_failed=1
        else
            git_failed=1
            git_no_worktree=1
        fi
        git_errors=$(cat "$git_err_file" 2>/dev/null)
        rm -f "$git_err_file" 2>/dev/null
        if [ $git_failed -ne 0 ]; then
            # A project that is not under git at all is a supported setup, not
            # a fault; the page tells the two apart by no_repository. It is
            # true only when git runs, finds no work tree, and no .git entry
            # (directory, gitfile or link) exists here or above: a damaged .git
            # draws the same git message as none, and the wording of that
            # message depends on the locale.
            no_repository=false
            if [ "$git_no_worktree" = 1 ] && command -v git >/dev/null 2>&1; then
                no_repository=true
                probe_dir=$(pwd -P)
                while [ -n "$probe_dir" ]; do
                    if [ -e "$probe_dir/.git" ] || [ -L "$probe_dir/.git" ]; then no_repository=false; break; fi
                    [ "$probe_dir" = "/" ] && break
                    probe_dir=$(dirname "$probe_dir")
                    # Stop where git stops looking.
                    case ":${GIT_CEILING_DIRECTORIES:-}:" in *":$probe_dir:"*) break ;; esac
                done
            fi
            error_json=$(printf '%s' "${git_errors:-git command failed}" | python3 -c 'import sys,json; print(json.dumps(sys.stdin.buffer.read().decode("utf-8", errors="replace").strip()))')
            json_response "{\"success\": false, \"no_repository\": $no_repository, \"error\": $error_json}"
            exit 0
        fi

        # Get modified files in inventory/host_vars/ (.yaml or .yml):
        # unstaged + staged + untracked
        modified_files=$(printf '%s\n' "$modified_raw" | grep -E "inventory/host_vars/.*\.(yaml|yml)$" || true)
        staged_files=$(printf '%s\n' "$staged_raw" | grep -E "inventory/host_vars/.*\.(yaml|yml)$" || true)
        untracked_files=$(printf '%s\n' "$untracked_raw" | grep -E "inventory/host_vars/.*\.(yaml|yml)$" || true)

        # Combine, extract hostnames (strip either extension), make unique
        all_hostnames=$(echo -e "${modified_files}\n${staged_files}\n${untracked_files}" | grep -v "^$" | sed 's|.*inventory/host_vars/||; s|/.*||; s/\.yaml$//; s/\.yml$//' | sort -u | grep -v "^$" || true)
        
        # Build JSON array
        if [ -z "$all_hostnames" ]; then
            json_response '{"success": true, "modified_devices": [], "count": 0}'
        else
            # Convert to JSON array using printf
            devices_json=$(echo "$all_hostnames" | while read -r h; do printf '"%s",' "$h"; done | sed 's/,$//')
            count=$(echo "$all_hostnames" | wc -l | tr -d ' ')
            json_response "{\"success\": true, \"modified_devices\": [${devices_json}], \"count\": ${count}}"
        fi
        ;;
    get-modified-files)
        # Get list of ALL modified files from git diff (for editor marking)
        cd "$ANSIBLE_DIR" || { json_response '{"success": false, "error": "Cannot access ansible directory"}'; exit 0; }
        ensure_safe_directory

        # Get modified files (staged and unstaged). quotePath=false keeps
        # non-ASCII paths raw instead of C-quoted (which broke the JSON below).
        modified=$(git -c core.quotePath=false diff --name-only 2>/dev/null || true)
        staged=$(git -c core.quotePath=false diff --cached --name-only 2>/dev/null || true)
        # git diff names files from the top of the repository, which can be
        # above ANSIBLE_DIR; --full-name makes ls-files do the same.
        untracked=$(git -c core.quotePath=false ls-files --full-name --others --exclude-standard 2>/dev/null || true)

        # Combine all, make unique, filter hidden (printf: no backslash mangling)
        all_files=$(printf '%s\n%s\n%s\n' "${modified}" "${staged}" "${untracked}" | grep -v "^$" | grep -v "^\.git" | sort -u || true)

        # Build JSON array (json.dumps: quotes/backslashes in paths stay valid JSON)
        if [ -z "$all_files" ]; then
            json_response '{"success": true, "modified_files": [], "count": 0}'
        else
            # git prints repository paths; the file tree marks editor paths.
            files_json=$(echo "$all_files" | repo_paths_to_editor_json "$(git rev-parse --show-toplevel 2>/dev/null)")
            count=$(printf '%s' "$files_json" | python3 -c 'import sys,json; print(len(json.load(sys.stdin)))')
            json_response "{\"success\": true, \"modified_files\": ${files_json}, \"count\": ${count}}"
        fi
        ;;
    image)
        # Serve image file (confined to EDITOR_ROOT, real image types only)
        FILE=$(echo "$QUERY_STRING" | sed -n 's/.*file=\([^&]*\).*/\1/p' | python3 -c "import sys, urllib.parse; print(urllib.parse.unquote(sys.stdin.read().strip()))")

        if ! validate_path "$FILE"; then
            echo "Status: 403 Forbidden"
            echo "Content-Type: text/plain"
            echo ""
            echo "Forbidden"
            exit 0
        fi

        # Only serve real image extensions.
        EXT=$(printf '%s' "${FILE##*.}" | tr '[:upper:]' '[:lower:]')
        case "$EXT" in
            png) MIME="image/png" ;;
            jpg|jpeg) MIME="image/jpeg" ;;
            gif) MIME="image/gif" ;;
            svg) MIME="image/svg+xml" ;;
            webp) MIME="image/webp" ;;
            bmp) MIME="image/bmp" ;;
            ico) MIME="image/x-icon" ;;
            *)
                echo "Status: 403 Forbidden"
                echo "Content-Type: text/plain"
                echo ""
                echo "Unsupported image type"
                exit 0
                ;;
        esac

        FULL_PATH="$EDITOR_ROOT/$FILE"
        if [ -f "$FULL_PATH" ]; then
            echo "Content-Type: $MIME"
            # The file comes from the repository. Opened as a page of its own
            # (a link, a redirect, a typed address) an SVG is a document whose
            # script would run in the admin's session: the sandbox stops that.
            # An <img> ignores the header and still shows the picture.
            echo "Content-Security-Policy: sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"
            echo "X-Content-Type-Options: nosniff"
            echo ""
            cat "$FULL_PATH"
        else
            echo "Status: 404 Not Found"
            echo "Content-Type: text/plain"
            echo ""
            echo "Image not found"
        fi
        exit 0
        ;;
    get-jinja-variables)
        # Extract Jinja2 variables from templates, group_vars, and host_vars
        cd "$ANSIBLE_DIR" || { json_response '{"success": false, "error": "Cannot access ansible directory"}'; exit 0; }
        
        # Collect all variables
        all_vars=""
        
        # 1. Scan .j2 templates for {{ variable }} patterns
        if [ -d "templates" ] || [ -d "roles" ]; then
            template_vars=$(find . -name "*.j2" -type f -print0 2>/dev/null | xargs -0 -r grep -ohE '\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)' 2>/dev/null | sed 's/{{[[:space:]]*//' | sort -u || true)
            all_vars="${all_vars}${template_vars}"$'\n'
        fi
        
        # 2. Scan group_vars YAML files for top-level keys
        if [ -d "inventory/group_vars" ]; then
            group_vars=$(find inventory/group_vars \( -name "*.yaml" -o -name "*.yml" \) -print0 2>/dev/null | xargs -0 -r grep -ohE '^[a-zA-Z_][a-zA-Z0-9_]*:' 2>/dev/null | sed 's/://' | sort -u || true)
            all_vars="${all_vars}${group_vars}"$'\n'
        fi
        
        # 3. Scan one host_vars file for schema (top-level keys)
        if [ -d "inventory/host_vars" ]; then
            sample_host=$(find inventory/host_vars -name "*.yaml" -type f 2>/dev/null | head -1)
            if [ -n "$sample_host" ]; then
                host_vars=$(grep -ohE '^[a-zA-Z_][a-zA-Z0-9_]*:' "$sample_host" 2>/dev/null | sed 's/://' | sort -u || true)
                all_vars="${all_vars}${host_vars}"$'\n'
            fi
        fi
        
        # 4. Scan roles defaults and vars
        if [ -d "roles" ]; then
            role_vars=$(find roles \( -path "*/defaults/*.yml" -o -path "*/defaults/*.yaml" -o -path "*/vars/*.yml" -o -path "*/vars/*.yaml" \) -print0 2>/dev/null | xargs -0 -r grep -ohE '^[a-zA-Z_][a-zA-Z0-9_]*:' 2>/dev/null | sed 's/://' | sort -u || true)
            all_vars="${all_vars}${role_vars}"$'\n'
        fi
        
        # Combine, deduplicate, filter
        unique_vars=$(echo "$all_vars" | grep -v "^$" | sort -u | grep -v "^#" | head -200)
        
        # Build JSON array
        if [ -z "$unique_vars" ]; then
            json_response '{"success": true, "variables": [], "count": 0}'
        else
            vars_json=$(echo "$unique_vars" | while read -r v; do [ -n "$v" ] && printf '"%s",' "$v"; done | sed 's/,$//')
            count=$(echo "$unique_vars" | wc -l | tr -d ' ')
            json_response "{\"success\": true, \"variables\": [${vars_json}], \"count\": ${count}}"
        fi
        ;;
    *)
        json_response '{"success": false, "error": "Unknown action"}'
        ;;
esac
