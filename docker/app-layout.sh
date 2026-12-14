#!/bin/bash
# The files of NFA as the image has them, built under another root.
#
#   app-layout.sh <source> <stage-root> <live-root>
#
# Setup → Update NFA in a container runs this from the release it was given:
# <source> is that release, <stage-root> an empty directory, <live-root> the
# container's own / (the image's Monaco editor and js-yaml are taken from it;
# they are downloaded when the image is built and are no part of a release).
# What is built is put in place by docker/inplace-update.py when the
# container starts again.
#
# The Dockerfile stays the recipe of the image. Every line of recipe() stands
# for one instruction of it, in the Dockerfile's order: "copy" for a COPY,
# "step" for a RUN, whose commands are repeated in app_step_<name> below with
# $R in front of the paths they write. nfa/test_docker_app_layout.py holds
# the two together, so that an instruction changed in one place and not in
# the other fails the tests.
set -euo pipefail

if [ "$#" -ne 3 ]; then
    echo "usage: $0 <source> <stage-root> <live-root>" >&2
    exit 64
fi
SRC=${1%/}
R=${2%/}
LIVE=${3%/}

case "$R" in
    /*) ;;
    *) echo "app-layout: the stage root has to be an absolute path: $R" >&2; exit 64 ;;
esac
case "$R" in
    *[!A-Za-z0-9_./-]*) echo "app-layout: unusable stage root: $R" >&2; exit 64 ;;
esac
if [ ! -f "$SRC/VERSION" ] || [ ! -d "$SRC/html" ] || [ ! -d "$SRC/nfa" ] || [ ! -d "$SRC/bin" ]; then
    echo "app-layout: $SRC is not an NFA release" >&2
    exit 65
fi
if [ -e "$R" ] && [ -n "$(ls -A "$R" 2>/dev/null)" ]; then
    echo "app-layout: the stage root is not empty: $R" >&2
    exit 65
fi

# COPY <source path> <image path>. A path ending in / is a directory whose
# contents are copied, as in the Dockerfile. What .dockerignore keeps out of
# the image is left out here as well. A COPY leaves its files to root.
copy() {
    local from="$SRC/$1" to="$R$2"
    case "$1" in
        */)
            [ -d "$from" ] || { echo "app-layout: missing in the release: $1" >&2; return 1; }
            mkdir -p "$to"
            cp -R -p "$from." "$to"
            find "$to" -name '__pycache__' -type d -prune -exec rm -rf {} +
            find "$to" -name '*.pyc' -type f -exec rm -f {} +
            # What a file manager leaves in a checkout is no part of a release.
            find "$to" -name '.DS_Store' -type f -exec rm -f {} +
            chown -R root:root "$to"
            ;;
        *)
            [ -f "$from" ] || { echo "app-layout: missing in the release: $1" >&2; return 1; }
            case "$2" in
                */) mkdir -p "$to"; to="$to$(basename "$1")" ;;
                *) mkdir -p "$(dirname "$to")" ;;
            esac
            cp -p "$from" "$to"
            chown root:root "$to"
            ;;
    esac
}

# A file or directory the image got when it was built, not from a release.
carry() {
    local from="$LIVE$1" to="$R$1"
    [ -e "$from" ] || { echo "app-layout: missing in this container: $1" >&2; return 1; }
    mkdir -p "$(dirname "$to")"
    cp -R -p "$from" "$to"
}

# One RUN of the Dockerfile. Its commands are joined by &&, which set -e does
# not watch, so the result of the whole list is checked here.
step() {
    if ! ( "app_step_$1" ); then
        echo "app-layout: step $1 failed" >&2
        return 1
    fi
}

app_step_directories() {
    mkdir -p $R/home/nfa/nfa/monitor-results/fabric-tables \
    && mkdir -p $R/home/nfa/nfa/lldp-results \
    && mkdir -p $R/home/nfa/nfa/alert-states \
    && mkdir -p $R/var/www/html/hstr \
    && mkdir -p $R/var/www/html/configs \
    && mkdir -p $R/var/www/html/monitor-results \
    && mkdir -p $R/var/www/html/topology \
    && mkdir -p $R/var/www/html/generated_config_folder \
    && mkdir -p $R/var/www/html/provision-uploads
}

app_step_nginx_site() {
    rm -f $R/etc/nginx/sites-enabled/default \
    && ln -sf /etc/nginx/sites-available/nfa $R/etc/nginx/sites-enabled/nfa
}

app_step_web_permissions() {
    chown -R nfa:www-data $R/var/www/html/ \
    && find $R/var/www/html -type d -exec chmod 775 {} \; \
    && find $R/var/www/html -type f -exec chmod 664 {} \; \
    && find $R/var/www/html -name '*.sh' -exec chmod 775 {} \;
}

app_step_bin_permissions() {
    chmod 755 $R/usr/local/bin/*
}

app_step_home_permissions() {
    chown -R nfa:nfa $R/home/nfa/ \
    && find $R/home/nfa/nfa -name '*.sh' -exec chmod 755 {} \; \
    && find $R/home/nfa/nfa -name '*.py' -exec chmod 755 {} \;
}

app_step_libexec_directory() {
    install -d -o root -g root -m 0755 $R/usr/local/libexec \
    && rm -f $R/home/nfa/nfa/backup_import.py $R/home/nfa/nfa/auth_users.py \
        $R/home/nfa/nfa/config_provenance.py
}

app_step_libexec_permissions() {
    chmod 0755 $R/usr/local/libexec/nfa-backup-import.py \
        $R/usr/local/libexec/nfa-auth-users.py \
        $R/usr/local/libexec/nfa-install-library.sh \
        $R/usr/local/libexec/nfa-setup-safety.py \
        $R/usr/local/libexec/nfa-config-provenance.py \
    && chmod 0644 $R/usr/local/libexec/nfa-notifications-shipped.yaml \
    && test ! -L $R/usr/local/libexec/nfa-backup-import.py \
    && test ! -L $R/usr/local/libexec/nfa-auth-users.py \
    && test ! -L $R/usr/local/libexec/nfa-install-library.sh \
    && test ! -L $R/usr/local/libexec/nfa-setup-safety.py \
    && test ! -L $R/usr/local/libexec/nfa-config-provenance.py \
    && test ! -L $R/usr/local/libexec/nfa-notifications-shipped.yaml \
    && test "$(stat -c '%u:%g:%a' $R/usr/local/libexec/nfa-backup-import.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' $R/usr/local/libexec/nfa-auth-users.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' $R/usr/local/libexec/nfa-install-library.sh)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' $R/usr/local/libexec/nfa-setup-safety.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' $R/usr/local/libexec/nfa-config-provenance.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' $R/usr/local/libexec/nfa-notifications-shipped.yaml)" = "0:0:644"
}

# The links point at the web root of the container, not at the stage.
app_step_topology_files() {
    mv $R/home/nfa/nfa/topology.dot $R/var/www/html/topology.dot \
    && mv $R/home/nfa/nfa/topology_config.yaml $R/var/www/html/topology_config.yaml \
    && ln -sf /var/www/html/topology.dot $R/home/nfa/nfa/topology.dot \
    && ln -sf /var/www/html/topology_config.yaml $R/home/nfa/nfa/topology_config.yaml \
    && chown nfa:www-data $R/var/www/html/topology.dot $R/var/www/html/topology_config.yaml \
    && chmod 664 $R/var/www/html/topology.dot $R/var/www/html/topology_config.yaml \
    && chown nfa:www-data $R/home/nfa/nfa/devices.yaml \
    && chmod 664 $R/home/nfa/nfa/devices.yaml
}

app_step_empty_inventory() {
    cd $R/home/nfa/nfa \
    && mv devices.yaml devices.yaml.example \
    && awk -v hint='# No devices yet. To add some here, delete the {} below and list them under that line, indented by two spaces: IP: Hostname @role' \
        '/^devices:/ { print hint; print "devices: {}"; exit } { print }' devices.yaml.example > devices.yaml \
    && grep -qx 'devices: {}' devices.yaml \
    && chown nfa:www-data devices.yaml devices.yaml.example \
    && chmod 664 devices.yaml devices.yaml.example
}

app_step_web_caches() {
    for f in device-cache.json fabric-scan-cache.json discovery-cache.json inventory.json; do \
        echo '{}' > $R/var/www/html/$f; \
    done \
    && chown nfa:www-data $R/var/www/html/device-cache.json $R/var/www/html/fabric-scan-cache.json \
       $R/var/www/html/discovery-cache.json $R/var/www/html/inventory.json \
    && chmod 664 $R/var/www/html/device-cache.json $R/var/www/html/fabric-scan-cache.json \
       $R/var/www/html/discovery-cache.json $R/var/www/html/inventory.json
}

app_step_entrypoint_permissions() {
    chmod +x $R/docker-entrypoint.sh
}

app_step_vrf_permissions() {
    chmod 0755 $R/usr/local/bin/nfa-vrf $R/usr/local/bin/curl
}

app_step_netagent_permissions() {
    chmod 0755 $R/usr/local/libexec/nfa-netagent-service
}

app_step_inplace_permissions() {
    chmod 0755 $R/usr/local/libexec/nfa-inplace-update.py
}

recipe() {
    step directories
    copy html/ /var/www/html/
    copy VERSION /var/www/html/
    copy README.md /var/www/html/guide/
    copy DOCKER.md /var/www/html/guide/
    carry /var/www/html/monaco
    carry /var/www/html/css/js-yaml.min.js
    copy nfa/ /home/nfa/nfa/
    copy bin/ /usr/local/bin/
    copy etc/nginx/sites-available/nfa /etc/nginx/sites-available/nfa
    step nginx_site
    step web_permissions
    step bin_permissions
    step home_permissions
    step libexec_directory
    copy nfa/backup_import.py /usr/local/libexec/nfa-backup-import.py
    copy nfa/auth_users.py /usr/local/libexec/nfa-auth-users.py
    copy install.sh /usr/local/libexec/nfa-install-library.sh
    copy html/setup_safety.py /usr/local/libexec/nfa-setup-safety.py
    copy nfa/config_provenance.py /usr/local/libexec/nfa-config-provenance.py
    copy nfa/notifications.yaml /usr/local/libexec/nfa-notifications-shipped.yaml
    step libexec_permissions
    step topology_files
    step empty_inventory
    step web_caches
    copy docker/docker-entrypoint.sh /docker-entrypoint.sh
    step entrypoint_permissions
    copy docker/nfa-vrf /usr/local/bin/nfa-vrf
    copy docker/curl-vrf /usr/local/bin/curl
    step vrf_permissions
    copy docker/nfa-netagent-service /usr/local/libexec/nfa-netagent-service
    step netagent_permissions
    copy docker/inplace-update.py /usr/local/libexec/nfa-inplace-update.py
    step inplace_permissions
}

mkdir -p "$R/etc/nginx/sites-enabled"
recipe
# The staging helper belongs to the running image and may predate the
# manifest. The layout and the next boot helper both come from the release.
if [[ "$R" == */pending/root ]]; then
    python3 "$SRC/docker/inplace-update.py" manifest --root "$R" > "$R/../manifest.json"
fi
echo "app-layout: NFA $(cat "$SRC/VERSION") is laid out under $R"
