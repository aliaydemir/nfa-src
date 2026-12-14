#!/bin/bash
# The update from inside a container (Setup → Update NFA), end to end.
# Usage: sudo bash docker/test-inplace-update.sh [image-tag]
#
# Run it from an NFA checkout, on a host with Docker, against an image that
# has the update program (docker/inplace-update.py), built from this checkout
# or from an earlier commit. The releases it puts in are made of the commit
# that is checked out (git archive HEAD), with higher version numbers.
#
# It starts one container of the image, with volumes where the guide has
# them and the restart policy of the guide, publishes nothing on the host,
# and checks that
#   1. a newer release is put in: the container comes back by itself, runs
#      that version, and what is on its volumes is as it was;
#   2. a release that does not start is taken out again by the start after it;
#   3. so is a release whose nginx cannot take its port: "nginx -t" passes
#      there, and the release is kept only once its web server answers;
#   4. a release that needs a newer image is refused and changes nothing;
#   5. the container, created again, runs the NFA of its image and says that
#      its data has seen a newer one.
# The container, its volumes and the files of this test are removed at the end.

set -euo pipefail

IMAGE="${1:-nfa:latest}"
NAME="nfa-inplace-test-$$-$RANDOM"
LABEL="com.nfa.regression-test=inplace-update-$NAME"
CHECKOUT=$(cd "$(dirname "$0")/.." && pwd -P)
WORK=$(mktemp -d)
TOOL=/usr/local/libexec/nfa-inplace-update.py
VOLUMES=(config system-config monitor-results)

cleanup() {
    local owned volume
    owned=$(docker ps -aq --filter "name=^/${NAME}$" --filter "label=$LABEL" 2>/dev/null || true)
    [ -z "$owned" ] || docker rm -f "$owned" >/dev/null 2>&1 || true
    for volume in "${VOLUMES[@]}"; do
        docker volume rm "$NAME-$volume" >/dev/null 2>&1 || true
    done
    rm -rf -- "$WORK"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

fail() {
    echo "FAIL: $*" >&2
    echo "--- container log ---" >&2
    docker logs --tail 60 "$NAME" >&2 2>&1 || true
    echo "--- update log ---" >&2
    docker exec "$NAME" cat /tmp/inplace-test.log >&2 2>&1 || true
    exit 1
}

start_container() {
    local volume arguments=()
    for volume in "${VOLUMES[@]}"; do
        arguments+=(-v "$NAME-$volume:/home/nfa/nfa/$volume")
    done
    docker run -d --name "$NAME" --label "$LABEL" --privileged --restart unless-stopped \
        -e NFA_DHCP_MODE=disabled -e DHCP_AUTOSTART=false -e NFA_SSHD=no \
        "${arguments[@]}" "$IMAGE" >/dev/null
}

# The web server answers, through fcgiwrap, in the container that runs now.
wait_ready() {
    local attempt
    for ((attempt = 1; attempt <= 90; attempt++)); do
        if docker exec "$NAME" bash -c \
            'nfa-vrf curl -fsS "http://127.0.0.1/auth-api?action=check" | grep -q authenticated' \
            >/dev/null 2>&1; then
            return 0
        fi
        sleep 2
    done
    fail "the container did not come up within 180 seconds"
}

started_at() { docker inspect -f '{{.State.StartedAt}}' "$NAME"; }
running_version() { docker exec "$NAME" cat /var/www/html/VERSION; }
state() { docker exec "$NAME" python3 -c 'import json; print(json.load(open("/var/lib/nfa-inplace/status.json"))["last"].get("state", ""))'; }
state_is() { [ "$(state 2>/dev/null)" = "$1" ]; }

# A start keeps a release, and notes the version that runs, a moment after
# its web server answers: wait up to half a minute for what it then writes.
wait_for() {
    local attempt
    for ((attempt = 1; attempt <= 30; attempt++)); do
        if "$@" >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
    done
    return 1
}

# A release made of this checkout: <directory name> <version> [command that changes it]
make_release() {
    local directory="$WORK/$1"
    mkdir -p "$directory"
    git -C "$CHECKOUT" archive --format=tar --prefix=nfa-src/ HEAD | tar -x -C "$directory"
    printf '%s\n' "$2" > "$directory/nfa-src/VERSION"
    if [ -n "${3:-}" ]; then
        ( cd "$directory/nfa-src" && eval "$3" )
    fi
}

# The start script of a release, changed so that something else holds the HTTP
# port when nginx is started: "nginx -t" passes, and nginx ends at once.
hold_the_port() {
    local script=docker/docker-entrypoint.sh
    [ "$(tail -n 1 "$script")" = "exec nginx -g 'daemon off;'" ] || return 1
    sed -i '$d' "$script"
    cat >> "$script" <<'HOLD'
python3 -c 'import socket, time
s = socket.socket()
s.bind(("0.0.0.0", 80))
s.listen(1)
time.sleep(3600)' &
sleep 2
exec nginx -g 'daemon off;'
HOLD
}

# Lay a release out in the container, as Setup does. Prints nothing; its exit
# status is the one of the program.
stage() {
    docker exec "$NAME" rm -rf /tmp/inplace-src
    docker cp "$WORK/$1/nfa-src" "$NAME:/tmp/inplace-src" >/dev/null
    local job
    job=$(printf 'a%.0s' {1..32})
    docker exec "$NAME" bash -c "echo __NFA_JOB__:$job > /tmp/inplace-test.log; python3 $TOOL stage --source /tmp/inplace-src --log /tmp/inplace-test.log --job $job >> /tmp/inplace-test.log 2>&1"
}

# Have the container started again, as Setup does, and wait for the start
# that follows. $1: how many starts the update takes (2 when the first fails).
restart_and_wait() {
    local before attempt
    before=$(started_at)
    docker exec "$NAME" python3 "$TOOL" restart >/dev/null 2>&1 || true
    for ((attempt = 1; attempt <= 60; attempt++)); do
        [ "$(started_at)" != "$before" ] && break
        sleep 1
    done
    [ "$(started_at)" != "$before" ] || fail "the container was not started again"
    wait_ready
}

command -v docker >/dev/null || { echo "docker is required" >&2; exit 2; }
git -C "$CHECKOUT" rev-parse HEAD >/dev/null 2>&1 || { echo "run this from a git checkout of NFA" >&2; exit 2; }
docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "no such image: $IMAGE" >&2; exit 2; }

echo "== starting a container of $IMAGE"
start_container
wait_ready
docker exec "$NAME" test -f "$TOOL" || fail "$IMAGE has no update program; build it from this checkout"
IMAGE_VERSION=$(running_version)
docker exec "$NAME" bash -c 'echo kept > /home/nfa/nfa/config/inplace-test-marker'
echo "   NFA $IMAGE_VERSION is running"

echo "== 1. a newer release is put in"
make_release newer 90.0.1 'echo "from the release" > html/inplace-test.txt'
stage newer || fail "the release was refused"
[ "$(running_version)" = "$IMAGE_VERSION" ] || fail "preparing the release changed the running NFA"
restart_and_wait
[ "$(running_version)" = 90.0.1 ] || fail "NFA $(running_version) runs, not 90.0.1"
wait_for state_is active || fail "the update is '$(state)', not active"
docker exec "$NAME" grep -qx '__NFA_DONE__:0' /tmp/inplace-test.log || fail "the update log has no result"
docker exec "$NAME" grep -qx kept /home/nfa/nfa/config/inplace-test-marker || fail "the settings volume lost a file"
[ "$(docker exec "$NAME" readlink /home/nfa/nfa/devices.yaml)" = /home/nfa/nfa/config/devices.yaml ] \
    || fail "the inventory is not the one of the settings volume"
docker exec "$NAME" grep -qx 'from the release' /var/www/html/inplace-test.txt || fail "a file of the release is missing"
docker exec "$NAME" test -d /var/www/html/monaco/vs || fail "the editor of the image is gone"
[ "$(docker exec "$NAME" cat /usr/local/share/nfa/image-version)" = "$IMAGE_VERSION" ] \
    || fail "the note of the image version was changed"
docker exec "$NAME" test ! -e /var/lib/nfa-inplace/pending || fail "the prepared files were left behind"
echo "   NFA 90.0.1 runs; settings and editor are in place"

echo "== 2. a release that does not start is taken out again"
make_release broken 90.0.2 \
    "sed -i '/^# ─── update hook ends ───\$/a echo \"this release does not start\"; exit 1' docker/docker-entrypoint.sh"
grep -q 'this release does not start' "$WORK/broken/nfa-src/docker/docker-entrypoint.sh" \
    || fail "the test could not make a release that does not start"
stage broken || fail "the release was refused"
restart_and_wait
[ "$(running_version)" = 90.0.1 ] || fail "NFA $(running_version) runs, not the 90.0.1 from before"
[ "$(state)" = failed ] || fail "the update is '$(state)', not failed"
docker exec "$NAME" grep -qx '__NFA_DONE__:1' /tmp/inplace-test.log || fail "the update log does not say that it failed"
# Put back after a start that failed, not left out because it could not be put in.
docker exec "$NAME" grep -q 'NFA 90.0.2 did not get as far as its web server when it was started; NFA 90.0.1 was put back' /tmp/inplace-test.log \
    || fail "the update log does not say that NFA 90.0.1 was put back"
docker exec "$NAME" grep -qx 'from the release' /var/www/html/inplace-test.txt || fail "a file of the release before is missing"
docker exec "$NAME" grep -qx kept /home/nfa/nfa/config/inplace-test-marker || fail "the settings volume lost a file"
echo "   NFA 90.0.1 was put back"

echo "== 3. a release whose nginx cannot take its port is taken out again"
make_release port-taken 90.0.4 hold_the_port
grep -q 's.bind(("0.0.0.0", 80))' "$WORK/port-taken/nfa-src/docker/docker-entrypoint.sh" \
    || fail "the test could not make a release whose port is taken"
stage port-taken || fail "the release was refused"
restart_and_wait
[ "$(running_version)" = 90.0.1 ] || fail "NFA $(running_version) runs, not the 90.0.1 from before"
[ "$(state)" = failed ] || fail "the update is '$(state)', not failed"
docker exec "$NAME" grep -q 'NFA 90.0.4 did not get as far as its web server when it was started; NFA 90.0.1 was put back' /tmp/inplace-test.log \
    || fail "the update log does not say that NFA 90.0.1 was put back"
docker exec "$NAME" grep -qx '__NFA_DONE__:0' /tmp/inplace-test.log && fail "the update log calls the release running"
docker exec "$NAME" grep -qx kept /home/nfa/nfa/config/inplace-test-marker || fail "the settings volume lost a file"
echo "   NFA 90.0.1 was put back"

echo "== 4. a release that needs a newer image is refused"
make_release needs-image 90.0.3 'echo 999999 > docker/IMAGE_LEVEL'
before=$(started_at)
if stage needs-image; then fail "the release was accepted"; fi
docker exec "$NAME" grep -q 'needs a newer image than the one this container was created from' /tmp/inplace-test.log \
    || fail "the refusal does not name the image"
docker exec "$NAME" test ! -e /var/lib/nfa-inplace/pending || fail "a refused release left files behind"
[ "$(running_version)" = 90.0.1 ] && [ "$(started_at)" = "$before" ] || fail "the refusal changed the container"
echo "   refused; nothing changed"

echo "== 5. the container, created again, runs the NFA of its image"
docker rm -f "$NAME" >/dev/null
start_container
wait_ready
[ "$(running_version)" = "$IMAGE_VERSION" ] || fail "NFA $(running_version) runs, not the $IMAGE_VERSION of the image"
data_is_ahead() {
    docker exec "$NAME" python3 -c '
import json
status = json.load(open("/var/lib/nfa-inplace/status.json"))
assert status["behind_data"] is True and status["data_version"] == "90.0.1", status
'
}
wait_for data_is_ahead || fail "the container does not say that its data has seen NFA 90.0.1"
start_log_names_it() { docker logs "$NAME" 2>&1 | grep -q 'but its data was last used by NFA 90.0.1'; }
wait_for start_log_names_it || fail "the start log does not say that the data has seen NFA 90.0.1"
docker exec "$NAME" grep -qx kept /home/nfa/nfa/config/inplace-test-marker || fail "the settings volume lost a file"
echo "   NFA $IMAGE_VERSION runs and names NFA 90.0.1"

echo "PASS: update from inside a container ($IMAGE)"
