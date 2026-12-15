#!/bin/bash
# End-to-end test of the host updater on an isolated Docker host.
# sudo bash docker/test-host-update.sh [nfa:0.1.69 [matching-image.tar.gz [nfa:0.1.68]]]
# Requires a local versioned image. No pull, live NFA data, or switch inventory.
# The optional archive and its .sha256 must describe that same local image.
set -euo pipefail
umask 077

fail() { echo "FAIL: $*" >&2; exit 1; }
[[ $EUID = 0 ]] || fail 'Run as root on the Docker host'
for tool in docker curl python3 gzip sha256sum timeout; do
    command -v "$tool" >/dev/null || fail "Missing $tool"
done
UPDATER="$(cd "$(dirname "$0")" && pwd -P)/nfa-docker-update.sh"
[[ -f "$UPDATER" ]] || fail "Missing $UPDATER"
IMAGE=${1:-nfa:0.1.69}
[[ "$IMAGE" =~ ^nfa:[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 'Specify an installed nfa:<version> tag'
SOURCE=${3:-$IMAGE}
[[ "$SOURCE" =~ ^nfa:[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail 'Specify an installed nfa:<version> source tag'
docker image inspect "$SOURCE" >/dev/null
IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$IMAGE")
ARCH=$(docker image inspect -f '{{.Architecture}}' "$IMAGE")
WORK=$(mktemp -d /var/tmp/nfa-test-XXXXXXXXXXXX)
PREFIX=${WORK##*/}
LABEL="com.nfa.regression-test=$PREFIX"
NAMES=("$PREFIX-settings" "$PREFIX-minimum" "$PREFIX-persistent")

# The updater keeps a renamed source and may retain a failed candidate. Match
# both test label and random prefix, even if a test stopped half way through.
cleanup() {
    local status=$? id name volume owner
    trap - EXIT INT TERM
    set +e
    while read -r id name; do
        [[ "$name" == "$PREFIX"-* && "$id" =~ ^[0-9a-f]{64}$ ]] || continue
        docker container rm -f "$id" >/dev/null || status=1
    done < <(docker container ls -a --no-trunc --filter "label=$LABEL" --format '{{.ID}} {{.Names}}')
    for owner in "$LABEL" "${NAMES[@]/#/io.nfa.host-update.container=}"; do
        while read -r volume; do
            [[ "$volume" == "$PREFIX"-* ]] || continue
            docker volume rm "$volume" >/dev/null || status=1
        done < <(docker volume ls -q --filter "label=$owner")
    done
    [[ "$WORK" == /var/tmp/nfa-test-???????????? ]] && rm -rf -- "$WORK"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [[ -n "${2:-}" ]]; then
    ARCHIVE=$(realpath "$2")
    [[ -s "$ARCHIVE.sha256" ]] || fail 'Missing archive checksum'
    # Loading a supplied tarball must never retag any unrelated image.
    python3 - "$ARCHIVE" "$IMAGE" "$IMAGE_ID" <<'PY'
import hashlib, json, subprocess, sys, tarfile
archive, image, expected = sys.argv[1:]
with tarfile.open(archive, 'r:gz') as f:
    record, = json.load(f.extractfile('manifest.json'))
    tags = set(record['RepoTags'])
    if image not in tags or tags - {image, 'nfa:latest'}:
        sys.exit("Unexpected archive tags")
    actual = 'sha256:' + hashlib.sha256(f.extractfile(record['Config']).read()).hexdigest()
    if actual != expected:
        # Docker with the containerd image store reports an OCI manifest digest.
        index = json.load(f.extractfile('index.json'))
        assert {m['digest'] for m in index['manifests']} == {expected}
        blob = f.extractfile(expected.replace('sha256:', 'blobs/sha256/')).read()
        assert 'sha256:' + hashlib.sha256(blob).hexdigest() == expected
        assert json.loads(blob)['config']['digest'] == actual
    for tag in tags:
        installed = subprocess.check_output(['docker','image','inspect','-f','{{.Id}}',tag], text=True).strip()
        if installed != expected:
            sys.exit("The archive must match the installed image and all its tags")
PY
else
    ARCHIVE="$WORK/nfa-$ARCH.tar.gz"
    echo "== exporting $IMAGE for the offline test"
    docker image save "$IMAGE" | gzip -1 > "$ARCHIVE"
    (cd "$WORK" && sha256sum "${ARCHIVE##*/}") > "$ARCHIVE.sha256"
fi

# First three are the settings-only example. The full example adds sixteen.
MOUNTS=(
    /home/nfa/nfa/config /home/nfa/nfa/system-config /home/nfa/.ssh
    /home/nfa/ansible /home/nfa/netagent /home/nfa/nfa/monitor-results
    /home/nfa/nfa/lldp-results /home/nfa/nfa/alert-states
    /var/lib/nfa/lldp-jobs /var/lib/nfa/assets-jobs /var/lib/nfa/upgrade-jobs
    /var/lib/nfa/ai /var/lib/nfa/provision-jobs /var/lib/nfa/provision-state
    /var/lib/dhcp /var/www/html/configs /var/www/html/hstr
    /var/www/html/generated_config_folder /var/www/html/provision-uploads
    /home/nfa/.nfa-state /var/lib/nfa/triggers
)

wait_healthy() {
    local attempt expected=${1:-$IMAGE}
    for ((attempt=0; attempt<70; attempt++)); do
        if [[ $(docker container inspect -f '{{.State.Health.Status}}' "$NAME") == healthy ]] &&
           [[ $(curl --noproxy '*' -fsS --max-time 2 "http://127.0.0.1:$PORT/VERSION") == "${expected#*:}" ]]; then
            return
        fi
        sleep 1
    done
    fail "$NAME did not become healthy on the expected port"
}

start_fixture() {
    local i volume args=()
    for ((i=0; i<COUNT; i++)); do
        volume="$NAME-source-$i"
        docker volume create --label "$LABEL" "$volume" >/dev/null
        [[ $(docker volume inspect -f '{{index .Labels "com.nfa.regression-test"}}' "$volume") == "$PREFIX" ]] ||
            fail "Volume collision: $volume"
        args+=(-v "$volume:${MOUNTS[i]}")
    done
    PORT=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')
    OLD=$(docker run --pull=never -d --name "$NAME" --label "$LABEL" --network bridge \
        --privileged --restart unless-stopped -p "127.0.0.1:$PORT:80" -e TZ=UTC \
        -e NFA_DHCP_MODE=disabled -e DHCP_AUTOSTART=false -e NFA_SSHD=no "${args[@]}" "$SOURCE")
    wait_healthy "$SOURCE"
    # Change the application files even when config/ is an empty directory
    # instead of a volume. The original, live file has to win over defaults.
    docker exec -i "$OLD" bash -se -- "$NAME" "$COUNT" <<'SEED'
set -eu
printf '\n# %s\n' "$1" >> /home/nfa/nfa/devices.yaml
printf '\n# %s\n' "$1" >> /etc/nfa.conf
printf '{"devices":{"fixture":"%s"},"interfaces":{}}\n' "$1" > /var/www/html/display-aliases.json
for path in /home/nfa/{.ssh,ansible,netagent} /home/nfa/nfa/{monitor-results,lldp-results,alert-states} \
            /var/www/html/{configs,hstr,generated_config_folder,provision-uploads}; do
    printf '%s\n' "$1" > "$path/.test-preserved"
    chown nfa:nfa "$path/.test-preserved"
done
if [[ $2 != 0 ]]; then
    # Reproduce the old Docker copy issue on the settings-only installation.
    owner=nfa
    if [[ $2 = 3 ]]; then owner=root; fi
    cd /home/nfa
    install -d -o "$owner" -g "$owner" -m 775 .nfa-state
    for f in update.start.lock run.start.lock update.last-job; do
        install -o "$owner" -g "$owner" -m 664 /dev/null ".nfa-state/$f"
    done
fi
SEED
}

run_host_update() {
    timeout 240 bash "$UPDATER" --container "$NAME" --backup-dir "$WORK/backup" \
        --archive "$ARCHIVE" --timeout 40 "$@"
}

test_invalid_checksums() {
    local original=$ARCHIVE digest
    local ARCHIVE="$WORK/checks/${original##*/}"
    mkdir "$WORK/checks"
    # Keep an optional caller-provided archive and its checksum untouched.
    cp --reflink=auto "$original" "$ARCHIVE"
    for digest in invalid "$(printf '%064d' 0)"; do
        printf '%s  %s\n' "$digest" "${ARCHIVE##*/}" > "$ARCHIVE.sha256"
        if run_host_update --yes; then
            fail 'Image with an invalid checksum accepted'
        fi
        [[ $(docker container inspect -f '{{.State.StartedAt}}' "$NAME") == "$before" ]] ||
            fail 'Invalid checksum interrupted the source'
    done
    echo '   malformed and mismatched SHA-256 refused without interrupting the source'
}

# Refuse one start of a newly created test container. All recovery actions and
# the health check on the original use the real Docker daemon.
test_rollback() {
    mkdir "$WORK/fixture-bin"
    cat > "$WORK/fixture-bin/docker" <<'WRAPPER'
#!/bin/bash
set -eu
if [[ $1 = start && ! -e "$REJECTED" ]]; then
    target=${!#}
    token=$("$REAL_DOCKER" container inspect -f '{{index .Config.Labels "com.nfa.regression-test"}}' "$target")
    id=$("$REAL_DOCKER" container inspect -f '{{.Id}}' "$target")
    if [[ "$token" == "$PREFIX" && "$id" != "$OLD" &&
          $("$REAL_DOCKER" container inspect -f '{{.Name}}' "$target") == "/$NAME" ]]; then
        printf '%s\n' "$id" > "$REJECTED"
        echo 'Injected candidate startup failure' >&2
        exit 125
    fi
fi
exec "$REAL_DOCKER" "$@"
WRAPPER
    chmod 700 "$WORK/fixture-bin/docker"
    if PATH="$WORK/fixture-bin:$PATH" REAL_DOCKER="$DOCKER_EXE" REJECTED="$WORK/rejected" \
       PREFIX="$PREFIX" OLD="$OLD" NAME="$NAME" run_host_update --yes; then
        fail 'The updater reported success after candidate start failed'
    fi
    [[ -s "$WORK/rejected" ]] || fail 'The rollback test never reached candidate startup'
    [[ $(docker container inspect -f '{{.Id}}' "$NAME") == "$OLD" ]] || fail 'Original container not restored'
    wait_healthy "$SOURCE"
    docker exec "$OLD" grep -Fxq "$NAME" /home/nfa/nfa/monitor-results/.test-preserved
    echo '   startup failure restored the original container and data'
}

check_replacement() {
    local new
    new=$(docker container inspect -f '{{.Id}}' "$NAME")
    [[ "$new" != "$OLD" ]] || fail 'No replacement was created'
    [[ $(docker container inspect -f '{{.State.Status}}' "$OLD") == exited ]] || fail 'Old container not retained'
    wait_healthy
    docker container inspect "$new" | python3 -c '
import json, sys
name, token, image, port, count, *paths = sys.argv[1:]
data, = json.load(sys.stdin)
host, cfg = data["HostConfig"], data["Config"]
assert cfg["Labels"]["com.nfa.regression-test"] == token and data["Image"] == image
assert host["Privileged"] and host["NetworkMode"] == "bridge"
assert host["RestartPolicy"]["Name"] == "unless-stopped"
assert host["PortBindings"] == {"80/tcp":[{"HostIp":"127.0.0.1", "HostPort":port}]}
assert {"TZ=UTC","NFA_DHCP_MODE=disabled","DHCP_AUTOSTART=false","NFA_SSHD=no"} <= set(cfg["Env"])
mounted = {m["Destination"]: m["Name"] for m in data["Mounts"] if m["RW"] and m["Type"]=="volume"}
assert set(mounted) == set(paths), mounted
for index, path in enumerate(paths[:int(count)]):
    assert mounted[path] == name+"-source-"+str(index), path
' "$NAME" "$PREFIX" "$IMAGE_ID" "$PORT" "$COUNT" "${MOUNTS[@]}"
    docker exec --user nfa -i "$new" bash -se -- "$NAME" <<'VERIFY'
set -eu
grep -Fxq "# $1" /home/nfa/nfa/devices.yaml
grep -Fxq "# $1" /etc/nfa.conf
grep -Fq "$1" /var/www/html/display-aliases.json
for path in /home/nfa/{.ssh,ansible,netagent} /home/nfa/nfa/{monitor-results,lldp-results,alert-states} \
            /var/www/html/{configs,hstr,generated_config_folder,provision-uploads}; do
    grep -Fxq "$1" "$path/.test-preserved"
done
cd /home/nfa/.nfa-state
test "$(stat -c '%U:%G' .)" = nfa:nfa
for f in update.start.lock run.start.lock; do
    (exec 9>>"$f"; flock -n 9)
done
if [[ -f update.last-job ]]; then test -w update.last-job; fi
t=$(mktemp -d .test.XXXXXXXX)
rmdir "$t"
VERIFY
    # Re-attach to a different container with no network or data writes.
    docker run --pull=never --rm --network none --read-only --label "$LABEL" \
       --name "$NAME-readback" --volumes-from "$new:ro" --entrypoint grep "$IMAGE_ID" \
       -Fxq "$NAME" /home/nfa/nfa/monitor-results/.test-preserved
    echo "   $COUNT -> 21 volumes, original data, owner and deployment options verified"
}

DOCKER_EXE=$(type -P docker)
mkdir "$WORK/backup"
for i in 0 1 2; do
    NAME=${NAMES[i]}
    case "$i" in 0) COUNT=3;; 1) COUNT=0;; 2) COUNT=19;; esac
    echo "== $NAME with $COUNT volume(s)"
    start_fixture
    if [[ $COUNT = 3 ]]; then
        before=$(docker container inspect -f '{{.State.StartedAt}}' "$OLD")
        run_host_update --check
        [[ $(docker container inspect -f '{{.State.StartedAt}}' "$NAME") == "$before" ]] ||
            fail 'Check mode restarted the source'
        test_invalid_checksums
        test_rollback
    fi
    run_host_update --yes
    check_replacement
    if [[ $COUNT = 19 ]]; then
        same=$(docker container inspect -f '{{.Id}}' "$NAME")
        run_host_update --yes
        [[ $(docker container inspect -f '{{.Id}}' "$NAME") == "$same" ]] || fail 'No-op replaced container'
        docker exec "$NAME" bash -ec 'touch /home/nfa/.nfa-state/update.start.lock
            chown root:root /home/nfa/.nfa-state/update.start.lock
            chmod 600 /home/nfa/.nfa-state/update.start.lock'
        OLD=$same
        run_host_update --yes
        check_replacement
        echo '   no-op and existing volume with a root-owned lock verified'
    fi
    docker stop --time 20 "$NAME" >/dev/null
done
echo "PASS: Docker host update ($IMAGE)"
