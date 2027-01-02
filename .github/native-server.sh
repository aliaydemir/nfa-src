#!/bin/bash
# What a user does with a native NFA, done for real on the server this runs
# on: only for a GitHub runner, a whole Ubuntu that is thrown away afterwards.
#
#   native-server.sh install   a first installation, two Ansible projects, a
#                              backup and its restore, an uninstall that keeps
#                              the data, started twice, an installation beside
#                              another website
#   native-server.sh update    from the last release: an update that is cut
#                              off, then one that is not
#   native-server.sh telemetry the telemetry stack of the last release, updated
#                              to the images of this one, until metrics arrive
#
# The tests in nfa/ run parts of these scripts against stand-ins. They passed
# while a first installation ended with an error, a restore deleted the SSH
# key, and an update whose connection was lost left no installation behind.
set -u -o pipefail
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "This changes the whole server it runs on: only for a GitHub runner." >&2; exit 2; }

part=${1:-}
src=$HOME/nfa-src
site=http://127.0.0.1
cookies=$(mktemp)
failed=0

ok() { echo "ok: $*"; }
wrong() {   # wrong TEXT [LOG]: the end of the log goes with it, an annotation can be read without a login
    failed=1
    echo "::error title=Native server, $part::$1$([ ! -s "${2:-}" ] || tail -25 "$2" | sed 's/%/%25/g; s/^/%0A/' | tr -d '\r\n')"
}
finish() { [ "$failed" = 0 ] && echo "all right: $part"; exit "$failed"; }

ask() { curl -sS -m 60 -b "$cookies" -c "$cookies" "$@"; }
setup() { ask -H 'Content-Type: application/json' -d "$1" "$site/setup-api.sh"; }
login() { ask -d "username=admin&password=$1&remember=false" "$site/auth-api?action=login" | grep -q '"success": *true'; }

install() {   # install LOG
    (cd "$src" && ./install.sh -y) > "$1" 2>&1
    local code=$?
    sudo systemctl stop cron   # the runs of this test are its own
    return $code
}
serves() {   # serves WHEN: the web interface is there and answers
    local unit
    for unit in nginx fcgiwrap.socket nfa-console; do
        systemctl is-active --quiet "$unit" || wrong "$1: $unit is not active"
    done
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$site/login.html")" = 200 ] || wrong "$1: no login page"
    curl -s "$site/auth-api?action=check" | grep -q '"authenticated"' || wrong "$1: the API does not answer"
}

first_installation() {
    install ~/install.log && ok "installed" || wrong "the first installation ended with an error" ~/install.log
    grep -q 'installation completed successfully' ~/install.log && grep -q 'admin / admin' ~/install.log ||
        wrong "the first installation did not say how to go on" ~/install.log
    serves "after the installation"
    ! systemctl is-enabled --quiet isc-dhcp-server || wrong "a DHCP server nobody asked for would start with the next boot" ~/install.log
    [ -z "$(systemctl list-units --failed --no-legend 'isc-dhcp-server*')" ] || wrong "a DHCP server nobody asked for is a failed unit" ~/install.log
    login admin && ok "signed in" || wrong "the default login does not work"
    grep -A 3 'Downloading Monaco' ~/install.log > ~/downloads.log
    [ -s /var/www/html/monaco/vs/loader.js ] ||
        wrong "what the Fabric Editor needs was not downloaded" ~/downloads.log
    # The groups of this shell are older than the installation.
    sudo -H -u "$USER" nfa > ~/run.log 2>&1 || true
    sudo test -s /var/www/html/monitor-results/bgp-analysis.html && ok "the first run made its reports" || wrong "the first run made no report" ~/run.log
    # Closed to the other accounts of the server, and open to the web server
    for folder in configs hstr monitor-results generated_config_folder; do
        ! sudo -u nobody ls "/var/www/html/$folder" > /dev/null 2>&1 || wrong "every account of this server can read $folder"
    done
    [ "$(ask -o /dev/null -w '%{http_code}' "$site/monitor-results/bgp-analysis.html")" = 200 ] &&
        ok "the reports are for whoever has signed in" || wrong "the web server cannot read the reports"
}

project() {   # project FOLDER: an Ansible project as its owner has it
    mkdir -p "$1"/{inventory/host_vars,playbooks,files,backups/run} && chmod 700 "$1/backups" "$1/backups/run"
    echo '[leafs]' > "$1/inventory/inventory.ini"
    ssh-keygen -q -t ed25519 -N '' -f "$1/files/key"
    git init -q "$1" && printf '#!/bin/sh\n# git lfs post-merge\n' > "$1/.git/hooks/post-merge"
}
the_pages_save_in() {   # the_pages_save_in FOLDER HOW
    ask -H 'Content-Type: application/json' -d '{"content":"lo_ip: 192.0.2.1/32","create_only":true,"page_api":2}' \
        "$site/ansible-api?action=write&file=inventory/host_vars/leaf1.yaml" > ~/saved.json
    grep -q '"success": *true' ~/saved.json && sudo -u www-data mkdir "$1/backups/of-the-page" &&
        ok "the pages save in a project $2" || wrong "the pages cannot save in a project $2" ~/saved.json
    echo '# from the shell' >> "$1/inventory/host_vars/leaf1.yaml" || wrong "its owner cannot change what a page has saved"
    [ "$(stat -c %a "$1/files/key" "$1/backups/run" | tr '\n' ' ')" = '600 700 ' ] && grep -q 'git lfs' "$1/.git/hooks/post-merge" &&
        ok "keys, old deploys and hooks are as they were" || wrong "the key, the old deploys or the hook of a project $2 changed"
}
ansible_projects() {
    the_pages_save_in ~/found "the installer has found"
    project ~/later
    setup "{\"action\":\"set-ansible\",\"ansible_dir\":\"$HOME/later\"}" > ~/connected.json
    grep -q '"ready": *true' ~/connected.json || wrong "a project connected in Setup is not ready" ~/connected.json
    the_pages_save_in ~/later "connected in Setup"
}

new_key() { rm -f ~/.ssh/id_ed25519*; ssh-keygen -q -t ed25519 -N '' -C "$1" -f ~/.ssh/id_ed25519; }
restore() {
    python3 -c 'import json, sys; print(json.dumps({"action": "backup-import", "data": json.load(sys.stdin)["data"]}))' < ~/backup.json > ~/restore.json
    ask -H 'Content-Type: application/json' -d "@$HOME/restore.json" "$site/setup-api.sh" | tee ~/restored.json
}
backup_and_restore() {
    local saved installed
    mkdir -p -m 700 ~/.ssh && chmod 700 ~/.ssh
    new_key saved; saved=$(cat ~/.ssh/id_ed25519.pub)
    setup '{"action":"backup-export","include_key":true}' > ~/backup.json
    new_key installed; installed=$(cat ~/.ssh/id_ed25519.pub)

    sudo mkdir -p /etc/cron.d/nfa.nfa-root-stage/in-the-way   # the last step of a restore cannot be done
    restore | grep -q '"success": *false' || wrong "a restore that could not end did not say so" ~/restored.json
    sudo rm -r /etc/cron.d/nfa.nfa-root-stage
    [ -s ~/.ssh/id_ed25519 ] && [ "$(cat ~/.ssh/id_ed25519.pub)" = "$installed" ] &&
        ok "a restore that failed left the SSH key" || wrong "a restore that failed took the SSH key with it" ~/restored.json

    restore | grep -q '"success": *true' || wrong "the restore failed" ~/restored.json
    [ -s ~/.ssh/id_ed25519 ] && [ "$(cat ~/.ssh/id_ed25519.pub)" = "$saved" ] &&
        ok "the SSH key of the backup is back" || wrong "the SSH key of the backup is not back" ~/restored.json
}

kept() { (cd ~/nfa/uninstall-kept-data && find . -type f -exec sha256sum {} + | sort -k 2); }
uninstall_twice() {
    local before left
    echo '# marked' | tee -a ~/nfa/devices.yaml >> ~/nfa/bmc.yaml
    (cd "$src" && ./uninstall.sh -y --keep-data) > ~/uninstall.log 2>&1 && ok "uninstalled" ||
        wrong "the uninstall ended with an error" ~/uninstall.log
    for left in devices.yaml bmc.yaml; do
        grep -q '# marked' ~/nfa/uninstall-kept-data/setup/$left || wrong "$left was not kept" ~/uninstall.log
    done
    before=$(kept)
    (cd "$src" && ./uninstall.sh -y --keep-data) > ~/uninstall-again.log 2>&1
    [ "$(kept)" = "$before" ] && ok "started again it left what it had kept" ||
        wrong "started again it lost what it had kept" ~/uninstall-again.log
    left=$(sudo ls -d /etc/nfa* /var/lib/nfa /etc/cron.d/nfa /usr/local/bin/nfa* /etc/sudoers.d/www-data-nfa* 2>/dev/null)
    [ -z "$left" ] && ok "nothing else is left" || wrong "left behind: ${left//$'\n'/ }"
}

theirs() { sudo find /var/www/html -printf '%p %M %u:%g\n' -type f -exec sha256sum {} \; | sort; }
beside_another_website() {
    local before
    rm -rf ~/nfa
    echo 'their start page' | sudo tee /var/www/html/index.html > /dev/null
    echo 'their password' | sudo tee /var/www/html/config.php > /dev/null && sudo chmod 600 /var/www/html/config.php
    sudo rm -f /etc/nginx/sites-enabled/default
    echo 'server { listen 80 default_server; root /var/www/html; }' | sudo tee /etc/nginx/sites-enabled/theirs > /dev/null
    before=$(theirs)

    install ~/refused.log && wrong "nginx took two default servers" ~/refused.log
    grep -qi 'take default_server out' ~/refused.log && [ ! -e /etc/nfa.conf ] && sudo nginx -t 2> /dev/null &&
        ok "nginx refused the site before NFA was installed" || wrong "a site nginx refuses was found too late" ~/refused.log

    sudo sed -i 's/ default_server//' /etc/nginx/sites-enabled/theirs
    install ~/beside.log && [ -d ~/nfa/.git ] && ok "installed beside another website" ||
        wrong "the installation beside another website ended with an error" ~/beside.log
    serves "beside another website"
    [ "$(theirs)" = "$before" ] || wrong "the installation changed the files of another website" ~/beside.log
    (cd "$src" && ./uninstall.sh -y) > ~/uninstall-beside.log 2>&1 || wrong "that uninstall ended with an error" ~/uninstall-beside.log
    [ "$(theirs)" = "$before" ] && sudo nginx -t 2> /dev/null && ok "the other website is as it was" ||
        wrong "the uninstall changed another website" ~/uninstall-beside.log
}

marks() {   # what an update must not touch
    sudo sha256sum ~/nfa/devices.yaml ~/nfa/commands ~/nfa/monitor-results/marked \
        ~/nfa/notes/mine.txt ~/nfa/telemetry/docker-compose.override.yaml /var/www/html/cumulus-ztp.sh /etc/nfa-users.conf
    # These limits follow the ones that NFA comes with, until somebody has chosen others. What the rest says stays
    sudo cat ~/nfa/notifications.yaml | python3 -c 'import sys, yaml
text = sys.stdin.read(); said = yaml.safe_load(text)
for name in ("cpu_temp", "memory_usage"): said["thresholds"]["hardware"].pop(name + "_warning"), said["thresholds"]["hardware"].pop(name + "_critical")
print(said, "# marked" in text)' | sha256sum
    stat -c %Y ~/nfa/devices.yaml   # a newer one makes the collected assets old
}
limits='^ +(cpu_temp|memory_usage)_(critical|warning): '
the_last_release() {
    git -C "$src" -c advice.detachedHead=false checkout -q "$last"
    install ~/install.log || echo "the installer of $last ended with an error"
    git -C "$src" checkout -q "$want"
    serves "$last"
    # The groups of this shell are older than that installation.
    install ~/refused.log && wrong "an update in a shell without the group www-data went on" ~/refused.log
    grep -q 'log in again' ~/refused.log && ok "an update in an old shell says what to do" || wrong "an update in an old shell does not say what to do" ~/refused.log
    serves "after an update in an old shell"
}
update_it() {
    local before installer
    login admin
    ask -d 'target_user=admin&new_password=changed-here' "$site/auth-api?action=change-password" > ~/password.json
    setup '{"action":"set-cable-check","enabled":false}' > ~/setting.json
    echo '# marked' | sudo tee -a ~/nfa/devices.yaml ~/nfa/notifications.yaml /var/www/html/cumulus-ztp.sh > /dev/null
    echo marked > ~/nfa/monitor-results/marked
    echo uptime > ~/nfa/commands
    mkdir ~/nfa/notes && echo 'no file of NFA' | tee ~/nfa/notes/mine.txt > ~/nfa/telemetry/docker-compose.override.yaml
    before=$(marks)

    # The connection is lost while the files are being copied: a hangup for the
    # installer and everything it has started, and nobody reads its output.
    (cd "$src" && exec setsid ./install.sh -y) > ~/cut.log 2>&1 &
    installer=$!
    for _ in $(seq 1200); do
        grep -q 'Copying files to system directories' ~/cut.log && break
        sleep 0.05
    done
    sleep 0.4
    kill -HUP -- "-$installer"
    wait "$installer"
    [ "$(marks)" = "$before" ] && [ "$(cat /var/www/html/VERSION)" = "${last#v}" ] && cmp -s ~/nfa/monitor.sh <(git -C "$src" show "$last:nfa/monitor.sh") &&
        ok "an update that was cut off left $last as it was" || { cat /tmp/nfa-update-cut-off.* >> ~/cut.log 2>/dev/null; wrong "an update that was cut off lost something" ~/cut.log; }
    serves "after the update that was cut off"

    install ~/update.log && ok "updated from $last" || wrong "the update from $last ended with an error" ~/update.log
    [ "$(marks)" = "$before" ] && ok "the user's files are as they were" || wrong "the update from $last changed a file of the user" ~/update.log
    [ "$(sudo cat ~/nfa/notifications.yaml | grep -E "$limits" | cut -d'#' -f1 | tr -d ' ')" = "$(grep -E "$limits" "$src/nfa/notifications.yaml" | cut -d'#' -f1 | tr -d ' ')" ] ||
        wrong "the update from $last left the limits of an earlier version"
    grep -q '^CABLE_CHECK="\?false' /etc/nfa.conf || wrong "the update from $last changed a setting"
    login changed-here || wrong "the update from $last changed the password"
    cmp -s "$src/nfa/monitor.sh" ~/nfa/monitor.sh && cmp -s "$src/html/start.html" /var/www/html/start.html || wrong "the new files are not in place"
    serves "after the update"
}

invented_leaf() {   # invented_leaf BYTES: a counter as a switch sends it, but over HTTP
    curl -s -m 10 -H 'Content-Type: application/json' -d @- http://127.0.0.1:4318/v1/metrics > /dev/null <<EOF
{"resourceMetrics": [{"resource": {"attributes": [{"key": "net.host.name", "value": {"stringValue": "invented-leaf-01"}}]},
  "scopeMetrics": [{"metrics": [{"name": "nvswitch_interface_if_out_octets", "gauge": {"dataPoints": [
    {"attributes": [{"key": "interface", "value": {"stringValue": "swp1"}}], "timeUnixNano": "$(date +%s%N)", "asInt": "$1"}]}}]}]}]}
EOF
}
telemetry_stack() {
    local restarts seen=""
    (cd "$src" && ./install.sh --enable-telemetry) > ~/telemetry.log 2>&1 || wrong "the telemetry stack does not start" ~/telemetry.log
    # Docker starts a container of it while the update replaces its files, but
    # not while the containers are made anew at the end.
    : > ~/update.log
    until grep -q 'Update summary' ~/update.log; do docker restart -t 0 nfa-otel-collector; sleep 0.5; done > /dev/null 2>&1 &
    restarts=$!
    sudo -H -u "$USER" bash -c "cd '$src' && ./install.sh -y" > ~/update.log 2>&1 &&
        ok "updated from $last with telemetry" || wrong "the update from $last with telemetry ended with an error" ~/update.log
    kill "$restarts" 2> /dev/null
    grep -q 'Could not restart the telemetry stack' ~/update.log && wrong "the stack did not start again after the update" ~/update.log
    serves "after the update"
    # Up to 0.1.89 each port of the stack was open on every address, without a login
    local open=$(docker ps --filter name=nfa- --format '{{.Ports}}' | tr ',' '\n' | grep -E '(0\.0\.0\.0|\[::\]):[0-9]+->' | grep -v ':4317->')
    [ -z "$open" ] && [[ "$(docker port nfa-otel-collector 4317)" == *:4317 ]] &&
        ok "of the stack only the port of the switches is open" || wrong "ports of the stack that are open on every address: $open"
    login admin
    for _ in $(seq 24); do
        invented_leaf "$(date +%s)"
        sleep 5
        seen=$(ask "$site/fabric-api.sh?action=get-active-telemetry-devices")
        [[ "$seen" != *invented-leaf-01* ]] || break
    done
    docker logs nfa-otel-collector > ~/collector.log 2>&1
    [[ "$seen" == *invented-leaf-01* ]] && ok "the page sees a switch that sends metrics" || wrong "no metric reaches the page: $seen" ~/collector.log
    sudo -H -u "$USER" bash -c "cd '$src' && ./install.sh --disable-telemetry" > ~/off.log 2>&1 && [ -z "$(docker ps -aq --filter name=nfa-)" ] &&
        ok "the stack is gone again" || wrong "the telemetry stack was not removed" ~/off.log
}

if [ "$part" != logged-in-again ]; then
    git clone -q "$(cd "$(dirname "$0")/.." && pwd)" "$src" || exit 1
    # The devices.yaml that comes with NFA names example switches.
    sudo ip route add blackhole 192.168.200.0/24
    # A runner comes with web servers of its own.
    sudo systemctl disable --now apache2 nginx > /dev/null 2>&1
fi
case "$part" in
    install) project ~/found; first_installation; ansible_projects; backup_and_restore; uninstall_twice; beside_another_website; finish ;;
    update|telemetry)
        want=$(git -C "$src" rev-parse HEAD)
        last=$(git -C "$src" describe --tags --abbrev=0 --match 'v[0-9]*' HEAD^) || { wrong "no release to start from"; finish; }
        the_last_release
        if [ "$part" = telemetry ]; then telemetry_stack; finish; fi
        sudo -H -u "$USER" GITHUB_ACTIONS=true "$0" logged-in-again "$last" || failed=1
        finish ;;
    logged-in-again) last=$2; update_it; finish ;;
    *) echo "native-server.sh install|update|telemetry" >&2; exit 2 ;;
esac
