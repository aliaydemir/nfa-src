#!/bin/bash
# Run a playbook of the Ansible project: run-playbook.sh PROJECT PLAYBOOK [LIMIT] [bounce]
#
# The pages start it as the account NFA runs as, which has the key that Setup
# distributes. An empty LIMIT runs the playbook unrestricted. With "bounce" the
# plan of migration_bounce.py comes on standard input: its ports are bounced on
# the switches that this run deployed.
export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"
export ANSIBLE_FORCE_COLOR=true
export PATH="$HOME/.local/bin:$PATH"    # as in its shell: Ansible of pip or pipx
project=${1:?} playbook=${2:?} limit=${3:-} bounce=${4:-}
nfa_dir=$(cd -- "$(dirname -- "$0")" && pwd)

play() {
    ansible-playbook "$1" ${limit:+-l "$limit"}
}

cd -- "$project" || {
    echo "[!] $(id -un), the account that runs the playbooks, cannot enter this directory or a folder above it"
    exit 1
}
# Project-owned collections survive Docker recreation with the mounted
# ANSIBLE_DIR and let each automation repository declare its own versions
# instead of coupling the NFA core image to a live Galaxy service. The path
# that the project names in its ansible.cfg comes after them.
theirs=$(sed -nE 's/^[[:space:]]*collections_paths?[[:space:]]*=[[:space:]]*([^;]*[^;[:space:]]).*/\1/p' ansible.cfg 2>/dev/null | tail -n 1)
export ANSIBLE_COLLECTIONS_PATH="$project/collections:${theirs:-${ANSIBLE_COLLECTIONS_PATH:-$HOME/.ansible/collections:/usr/share/ansible/collections}}"
# ssh does not use a key of this account that others can read. Up to 0.1.81 an
# update opened the keys in the project, and a pull on the page brings them open.
find . \( -path ./backups -o -path ./.git \) -prune -o -type f -user "$(id -u)" -perm /077 -size -32k \
    -exec grep -lZ -e '^-----BEGIN .*PRIVATE KEY-----' {} + 2>/dev/null |
    while IFS= read -r -d '' key; do
        chmod go-rwx -- "$key" && echo "[i] A private key that others could read is private now: ${key#./}"
    done
plan=""
if [ -n "$bounce" ]; then
    # In a folder of its own: Ansible loads what lies beside a playbook
    kept=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$kept"' EXIT
    plan=$kept/plan.bounce.json
    cat > "$plan" || exit 1
fi

deploy_started=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if [[ "$playbook" == *generate_switch_nvue_yaml_configs.yaml ]]; then
    # Ansible does not write a file that would stay the same, and its time tells
    # the pages whether it is older than the variables: after a save that changes
    # nothing for this switch, or a "git checkout", it stayed old for good. The
    # file of every host that the run has finished gets the time of the run.
    run=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$run"' EXIT
    : > "$run/started"
    play "$playbook" | tee "$run/log"
    rc=${PIPESTATUS[0]}
    sed 's/\x1b\[[0-9;]*m//g; 0,/^PLAY RECAP/d' "$run/log" |
        sed -nE 's/^([^[:space:]]+)[[:space:]]*:[[:space:]]*ok=[1-9][0-9]* .*unreachable=0 .*failed=0 .*/\1/p' |
        while IFS= read -r host; do
            for file in "files/generated_config_folder/$host.yaml" "files/generated_config_folder/$host.yml"; do
                [ ! -f "$file" ] || [ "$file" -nt "$run/started" ] || touch -c -r "$run/started" -- "$file" 2>/dev/null || touch -c -- "$file"
            done
        done
else
    play "$playbook"
    rc=$?
fi
if [ "$rc" -ne 0 ] && [ ! -w . ]; then
    echo "[!] $(id -un), the account that runs the playbooks, cannot write in $project. This opens it:"
    if [ -e /usr/local/share/nfa/image-level ]; then     # the container has no ACLs
        echo "    chown -R $(id -un):www-data $(printf %q "$project")    (as root in the container)"
    else
        echo "    sudo -u $(stat -c %U .) bash -s $(printf %q "$project") $(id -un) < $nfa_dir/open-project.sh"
    fi
fi
if [ "$rc" -eq 0 ] && [ -n "$plan" ]; then
    # The deploy playbook exits 0 when it skips an unreachable switch,
    # so the bounce is limited to the switches whose deploy result of
    # this run is "applied"; a skipped switch still runs the old config.
    python3 "$nfa_dir/migration_bounce.py" --applied-only "$plan" "$project" "$deploy_started"
    selected=$?
    if [ "$selected" -eq 0 ] || [ "$selected" -eq 10 ]; then
        echo "=== PORT BOUNCE: remote recovery enabled ==="
        play "$plan"
        rc=$?
        if [ "$rc" -ne 0 ]; then
            # An unreachable poll may leave a remote async task running.
            # Keep the operation lock until its bounded recovery expires.
            echo "Port bounce failed or could not be confirmed; waiting 240s for remote recovery before releasing the lock."
            sleep 240
        fi
    fi
    if [ "$selected" -ne 0 ]; then
        # 12 (the run recorded no deploy result at all) and 1 (helper
        # error) printed their own line: no switch is known to be undeployed.
        if [ "$selected" -eq 10 ] || [ "$selected" -eq 11 ]; then
            echo "Deploy incomplete: the switches listed as NOT DEPLOYED above did not get the new config and their ports were not bounced. Run Deploy again once they are reachable."
        fi
        # A bounce failure keeps its own exit code
        [ "$rc" -ne 0 ] || rc=3
    fi
elif [ -n "$plan" ]; then
    # A failed deploy runs no bounce, but a switch of an earlier batch
    # may already run the new config: name every port left unbounced.
    echo "Port bounce NOT run: the deploy ended with exit code $rc."
    python3 "$nfa_dir/migration_bounce.py" --not-bounced "$plan" "$project" "$deploy_started"
    echo "Run Deploy again with the port bounce once the failure is fixed."
fi

# The playbook may have made the folder of the runs, and as private as a run in
# it. The pages, another account of its group, look which runs there were.
[ ! -O backups ] || chmod g+rwx backups
# Validate reads what was generated, and a pull on the page replaces it. Where
# the modes of a role do not allow that, the web server gets the right by name:
# the group may be a whole company.
find files/generated_config_folder -user "$(id -u)" \( \
    -type d ! -perm /070 -exec setfacl -m g::-,u:www-data:rwx {} + -o \
    -type d ! -perm -030 -exec setfacl -m g::rx,u:www-data:rwx {} + -o \
    -type f ! -perm -040 -exec setfacl -m g::-,u:www-data:r {} + \) 2>/dev/null
exit "$rc"
