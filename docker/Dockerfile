# NFA - Network Monitoring for Cumulus Linux Switches
# Single container: nginx + fcgiwrap + python3 + ssh + cron
FROM ubuntu:22.04

# docker/docker-build.sh sets this from the VERSION file.
ARG NFA_VERSION=unknown
LABEL maintainer="ali@nfa.dev"
LABEL description="NFA Network Monitoring"
LABEL version="${NFA_VERSION}"

# Prevent interactive prompts
ENV DEBIAN_FRONTEND=noninteractive
ENV TZ=UTC

# Install all dependencies in one layer
# bsdmainutils + bsdextrautils: 'column' command (moved in Ubuntu 22.04)
# openssh-client + sshpass: SSH to switches
# python3-yaml: devices.yaml parsing
# ruamel.yaml via pip: comment-preserving YAML editing
# /etc/localtime: a file below, not the link of tzdata. Docker would mount the
# one of the host over the time zone that a link leads to
RUN apt-get update && apt-get install -y --no-install-recommends \
    nginx fcgiwrap \
    python3 python3-yaml python3-pip python3-jmespath python3-wheel \
    openssh-client sshpass \
    sudo cron tzdata \
    iproute2 iputils-ping dnsutils tcpdump \
    curl jq git bsdmainutils bsdextrautils util-linux procps \
    dos2unix bash-completion colordiff net-tools bzip2 nano vim \
    tmux openssh-server \
    isc-dhcp-server \
    && pip3 install --no-cache-dir \
        ruamel.yaml requests \
        ansible-core==2.17.14 netaddr==1.3.0 \
        openpyxl rich "websocket-client>=1.8,<2" \
    && rm -rf /var/lib/apt/lists/* /etc/localtime

# Shell usability tools (eza as exa, syntax-highlighted nano, custom bashrc)
ARG TARGETARCH
COPY docker/dotf/exa-${TARGETARCH} /usr/bin/exa
COPY docker/dotf/nanorc /etc/nanorc
COPY docker/dotf/bashrc /etc/bash.bashrc
COPY docker/dotf/UTC /etc/localtime
COPY etc/tmux.conf /etc/tmux.conf
RUN chmod 755 /usr/bin/exa && chmod 644 /etc/nanorc /etc/bash.bashrc /etc/tmux.conf && echo "UTC" > /etc/timezone

# SSH server (port 2033 for container access). The entrypoint starts it only
# where the container runs with NFA_SSHD=yes.
RUN mkdir -p /run/sshd && \
    sed -i 's/^#Port 22/Port 2033/' /etc/ssh/sshd_config && \
    sed -i 's/^#PasswordAuthentication yes/PasswordAuthentication yes/' /etc/ssh/sshd_config && \
    sed -i 's/^#PubkeyAuthentication yes/PubkeyAuthentication yes/' /etc/ssh/sshd_config

# Create nfa user (matches host user pattern)
RUN useradd -m -s /bin/bash -G www-data nfa \
    && echo "nfa ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/nfa \
    && rm -f /home/nfa/.bashrc /home/nfa/.profile /home/nfa/.bash_logout \
    && rm -f /root/.bashrc /root/.profile /root/.bash_logout

# Allow www-data to run only the commands needed by CGI workflows.
RUN echo "www-data ALL=(nfa) NOPASSWD: /usr/bin/timeout, /usr/bin/ssh, /usr/bin/scp, /usr/bin/mkdir, /usr/bin/rm, /usr/bin/tee, /usr/bin/cat, /usr/bin/ssh-keygen, /usr/bin/bash, /bin/bash" > /etc/sudoers.d/www-data-nfa \
    && echo "www-data ALL=(root) NOPASSWD: /usr/bin/systemctl start isc-dhcp-server, /usr/bin/systemctl stop isc-dhcp-server, /usr/bin/systemctl restart isc-dhcp-server, /usr/bin/systemctl disable isc-dhcp-server, /usr/bin/systemctl enable isc-dhcp-server, /usr/bin/tee /etc/dhcp/dhcpd.conf, /usr/bin/tee /etc/dhcp/dhcpd.hosts, /usr/bin/tee /etc/dhcp/.nfa-validate.conf, /usr/bin/tee /etc/dhcp/.nfa-validate.hosts, /usr/bin/tee /etc/default/isc-dhcp-server, /usr/bin/tee /etc/nfa.conf, /usr/bin/cp, /usr/bin/mkdir, /usr/bin/rm, /usr/bin/mv -fT -- /etc/nfa.conf.nfa-root-stage /etc/nfa.conf, /usr/bin/mv -fT -- /etc/dhcp/dhcpd.conf.nfa-root-stage /etc/dhcp/dhcpd.conf, /usr/bin/mv -fT -- /etc/dhcp/dhcpd.hosts.nfa-root-stage /etc/dhcp/dhcpd.hosts, /usr/bin/mv -fT -- /etc/dhcp/dhcpd.host.nfa-root-stage /etc/dhcp/dhcpd.host, /usr/bin/mv -fT -- /etc/default/isc-dhcp-server.nfa-root-stage /etc/default/isc-dhcp-server, /usr/bin/sync -f /etc/nfa.conf.nfa-root-stage, /usr/bin/sync -f /etc/dhcp/dhcpd.conf.nfa-root-stage, /usr/bin/sync -f /etc/dhcp/dhcpd.hosts.nfa-root-stage, /usr/bin/sync -f /etc/dhcp/dhcpd.host.nfa-root-stage, /usr/bin/sync -f /etc/default/isc-dhcp-server.nfa-root-stage, /usr/bin/sync -f /etc, /usr/bin/sync -f /etc/dhcp, /usr/bin/sync -f /etc/default, /usr/bin/mv -fT -- /etc/crontab.nfa-root-stage /etc/crontab, /usr/bin/mv -fT -- /etc/cron.d/nfa.nfa-root-stage /etc/cron.d/nfa, /usr/bin/pkill -x dhcpd, /usr/local/libexec/nfa-dhcpd-guard, /usr/bin/cat /etc/dhcp/dhcpd.conf, /usr/bin/chmod, /usr/bin/chown" > /etc/sudoers.d/www-data-provision \
    && echo 'www-data ALL=(root) NOPASSWD: /usr/local/libexec/nfa-auth-users.py ""' > /etc/sudoers.d/www-data-nfa-auth \
    && chmod 440 /etc/sudoers.d/www-data-nfa /etc/sudoers.d/www-data-provision /etc/sudoers.d/www-data-nfa-auth

# Create directory structure
RUN mkdir -p /home/nfa/nfa/monitor-results/fabric-tables \
    && mkdir -p /home/nfa/nfa/lldp-results \
    && mkdir -p /home/nfa/nfa/alert-states \
    && mkdir -p /var/www/html/hstr \
    && mkdir -p /var/www/html/configs \
    && mkdir -p /var/www/html/monitor-results \
    && mkdir -p /var/www/html/topology \
    && mkdir -p /var/www/html/generated_config_folder \
    && mkdir -p /var/www/html/provision-uploads \
    && mkdir -p /home/nfa/.ssh \
    && mkdir -p /home/nfa/ansible \
    && chown nfa:www-data /home/nfa/ansible \
    && chmod 775 /home/nfa/ansible \
    && touch /home/nfa/ansible/NOTES.txt \
    && chown nfa:www-data /home/nfa/ansible/NOTES.txt \
    && chmod 664 /home/nfa/ansible/NOTES.txt \
    && chmod 700 /home/nfa/.ssh

# Where Setup installs NetAgent. The directory exists in the image and belongs
# to the NFA user, so that a new volume mounted on it does as well.
RUN install -d -o nfa -g nfa -m 0755 /home/nfa/netagent

# Copy web content
COPY html/ /var/www/html/
COPY VERSION /var/www/html/
# The Guide (guide.html) shows the documents of this release.
COPY README.md /var/www/html/guide/
COPY DOCKER.md /var/www/html/guide/
COPY CHANGELOG.md /var/www/html/guide/

# Download Monaco Editor (not in repo, installed at runtime on native)
RUN MONACO_VERSION="0.45.0" && TMP_DIR=$(mktemp -d) && \
    curl -sL "https://registry.npmjs.org/monaco-editor/-/monaco-editor-${MONACO_VERSION}.tgz" -o "$TMP_DIR/monaco.tgz" && \
    mkdir -p "$TMP_DIR/monaco" && \
    tar -xzf "$TMP_DIR/monaco.tgz" -C "$TMP_DIR/monaco" --strip-components=1 && \
    mkdir -p /var/www/html/monaco && \
    cp -r "$TMP_DIR/monaco/min/vs" /var/www/html/monaco/ && \
    rm -rf "$TMP_DIR"

# Copy nfa scripts
COPY nfa/ /home/nfa/nfa/
COPY bin/ /usr/local/bin/

# Copy nginx config
COPY etc/nginx/sites-available/nfa /etc/nginx/sites-available/nfa
RUN rm -f /etc/nginx/sites-enabled/default \
    && ln -sf /etc/nginx/sites-available/nfa /etc/nginx/sites-enabled/nfa

# Set ALL permissions explicitly (never rely on host umask or chmod +x)
# /var/www/html: nfa:www-data, dirs=775, files=664, scripts=775
RUN chown -R nfa:www-data /var/www/html/ \
    && find /var/www/html -type d -exec chmod 775 {} \; \
    && find /var/www/html -type f -exec chmod 664 {} \; \
    && find /var/www/html -name '*.sh' -exec chmod 775 {} \;
# /usr/local/bin: root-owned, readable+executable by ALL users (755)
RUN chmod 755 /usr/local/bin/*
# /home/nfa: nfa-owned, scripts=755
RUN chown -R nfa:nfa /home/nfa/ \
    && find /home/nfa/nfa -name '*.sh' -exec chmod 755 {} \; \
    && find /home/nfa/nfa -name '*.py' -exec chmod 755 {} \;

# Install the backup/import engine outside the service-user-writable app tree.
# This COPY deliberately occurs after the recursive /home ownership change.
RUN install -d -o root -g root -m 0755 /usr/local/libexec \
    && rm -f /home/nfa/nfa/backup_import.py /home/nfa/nfa/auth_users.py \
        /home/nfa/nfa/config_provenance.py
COPY --chown=root:root nfa/backup_import.py /usr/local/libexec/nfa-backup-import.py
COPY --chown=root:root nfa/auth_users.py /usr/local/libexec/nfa-auth-users.py
COPY --chown=root:root install.sh /usr/local/libexec/nfa-install-library.sh
COPY --chown=root:root html/setup_safety.py /usr/local/libexec/nfa-setup-safety.py
COPY --chown=root:root nfa/config_provenance.py /usr/local/libexec/nfa-config-provenance.py
# Pristine copy of the shipped defaults. The app-tree notifications.yaml becomes
# a symlink into the mounted config directory at startup, which leaves no
# reference to compare an upgraded image's defaults against.
COPY --chown=root:root nfa/notifications.yaml /usr/local/libexec/nfa-notifications-shipped.yaml
RUN chmod 0755 /usr/local/libexec/nfa-backup-import.py \
        /usr/local/libexec/nfa-auth-users.py \
        /usr/local/libexec/nfa-install-library.sh \
        /usr/local/libexec/nfa-setup-safety.py \
        /usr/local/libexec/nfa-config-provenance.py \
    && chmod 0644 /usr/local/libexec/nfa-notifications-shipped.yaml \
    && test ! -L /usr/local/libexec/nfa-backup-import.py \
    && test ! -L /usr/local/libexec/nfa-auth-users.py \
    && test ! -L /usr/local/libexec/nfa-install-library.sh \
    && test ! -L /usr/local/libexec/nfa-setup-safety.py \
    && test ! -L /usr/local/libexec/nfa-config-provenance.py \
    && test ! -L /usr/local/libexec/nfa-notifications-shipped.yaml \
    && test "$(stat -c '%u:%g:%a' /usr/local/libexec/nfa-backup-import.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' /usr/local/libexec/nfa-auth-users.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' /usr/local/libexec/nfa-install-library.sh)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' /usr/local/libexec/nfa-setup-safety.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' /usr/local/libexec/nfa-config-provenance.py)" = "0:0:755" \
    && test "$(stat -c '%u:%g:%a' /usr/local/libexec/nfa-notifications-shipped.yaml)" = "0:0:644"

# Setup topology files: real files in web root, symlinks in nfa dir
# Same pattern as native install - web UI edits files in /var/www/html/
# Scripts access them via symlink in /home/nfa/nfa/
RUN mv /home/nfa/nfa/topology.dot /var/www/html/topology.dot \
    && mv /home/nfa/nfa/topology_config.yaml /var/www/html/topology_config.yaml \
    && ln -sf /var/www/html/topology.dot /home/nfa/nfa/topology.dot \
    && ln -sf /var/www/html/topology_config.yaml /home/nfa/nfa/topology_config.yaml \
    && chown nfa:www-data /var/www/html/topology.dot /var/www/html/topology_config.yaml \
    && chmod 664 /var/www/html/topology.dot /var/www/html/topology_config.yaml \
    && chown nfa:www-data /home/nfa/nfa/devices.yaml \
    && chmod 664 /home/nfa/nfa/devices.yaml

# A new deployment starts without devices. nfa/devices.yaml in the repository
# is a sample inventory; as the live file it would have cron poll the sample's
# addresses from a container nobody has configured. Keep the sample next to the
# live file, which gets the sample's header and defaults with an empty device map.
# The web editor shows the file as it is: a comment says that the {} has to go.
RUN cd /home/nfa/nfa \
    && mv devices.yaml devices.yaml.example \
    && awk -v hint='# No devices yet. To add some here, delete the {} below and list them under that line, indented by two spaces: IP: Hostname @role' \
        '/^devices:/ { print hint; print "devices: {}"; exit } { print }' devices.yaml.example > devices.yaml \
    && grep -qx 'devices: {}' devices.yaml \
    && chown nfa:www-data devices.yaml devices.yaml.example \
    && chmod 664 devices.yaml devices.yaml.example

# Prepare DHCP server directories and config
RUN mkdir -p /etc/dhcp /var/lib/dhcp /var/run \
    && touch /var/lib/dhcp/dhcpd.leases \
    && touch /etc/dhcp/dhcpd.hosts \
    && chown nfa:www-data /etc/dhcp/dhcpd.hosts \
    && chmod 664 /etc/dhcp/dhcpd.hosts

# Create nfa config
RUN printf '%s\n' \
    '# NFA Configuration (Docker)' \
    'NFA_DIR=/home/nfa/nfa' \
    'NFA_USER=nfa' \
    'NFA_HOSTNAME=nfa' \
    'WEB_ROOT=/var/www/html' \
    'DHCP_HOSTS_FILE=/etc/dhcp/dhcpd.hosts' \
    'DHCP_CONF_FILE=/etc/dhcp/dhcpd.conf' \
    'DHCP_LEASES_FILE=/var/lib/dhcp/dhcpd.leases' \
    'ZTP_SCRIPT_FILE=/var/www/html/cumulus-ztp.sh' \
    'BASE_CONFIG_DIR=/home/nfa/nfa/sw-base' \
    'ANSIBLE_DIR=NoNe' \
    'EDITOR_ROOT=/home/nfa' \
    'SKIP_L1=false' \
    'SKIP_PREDICTIVE=false' \
    'MONITOR_TIMING=false' \
    'MONITOR_MAX_PARALLEL=100' \
    'MONITOR_COMMAND_TIMEOUT_SECONDS=20' \
    'PFC_ECN_MAX_PARALLEL=4' \
    'PFC_ECN_COLLECTION_BUDGET_SECONDS=60' \
    'PFC_ECN_PORT_TIMEOUT_SECONDS=5' \
    'PFC_ECN_PRIORITY=3' \
    'OPTICAL_COLLECTION_BUDGET_SECONDS=120' \
    'OPTICAL_PORT_TIMEOUT_SECONDS=5' \
    'LLDP_MAX_PARALLEL=100' \
    'ASSETS_MAX_PARALLEL=100' \
    'GET_CONFIGS_MAX_PARALLEL=100' \
    'GET_CONFIGS_SSH_TIMEOUT=60' \
    'SEND_CMD_MAX_PARALLEL=25' \
    'TELEMETRY_MAX_PARALLEL=25' \
    'FABRIC_SCAN_MAX_PARALLEL=100' \
    'TRANSCEIVER_FW_MAX_PARALLEL=10' \
    'TRANSCEIVER_FW_MIN_INTERVAL=1800' \
    'TRANSCEIVER_FW_SSH_TIMEOUT=300' \
    'TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY=skip' \
    'AI_FALLBACK_MODEL=' \
    > /etc/nfa.conf

# Create auth users file + sessions directory
# Entrypoint also recreates these if missing (self-healing)
RUN ADMIN_HASH=$(echo -n "admin" | openssl dgst -sha256 | awk '{print $2}') \
    && OPERATOR_HASH=$(echo -n "operator" | openssl dgst -sha256 | awk '{print $2}') \
    && echo "admin:$ADMIN_HASH:admin" > /etc/nfa-users.conf \
    && echo "operator:$OPERATOR_HASH:operator" >> /etc/nfa-users.conf \
    && chmod 600 /etc/nfa-users.conf \
    && chown www-data:www-data /etc/nfa-users.conf \
    && mkdir -p /var/lib/nfa/sessions /var/lib/nfa/upgrade-jobs /var/lib/nfa/ai \
    && chown -R www-data:www-data /var/lib/nfa \
    && chown nfa:www-data /var/lib/nfa/upgrade-jobs /var/lib/nfa/ai \
    && chmod 700 /var/lib/nfa/sessions \
    && chmod 775 /var/lib/nfa/upgrade-jobs \
    && chmod 2770 /var/lib/nfa/ai

# Create public cache files with correct permissions. AI state is deliberately
# kept outside the nginx document root under /var/lib/nfa/ai.
RUN for f in device-cache.json fabric-scan-cache.json discovery-cache.json inventory.json; do \
        echo '{}' > /var/www/html/$f; \
    done \
    && chown nfa:www-data /var/www/html/device-cache.json /var/www/html/fabric-scan-cache.json \
       /var/www/html/discovery-cache.json /var/www/html/inventory.json \
    && chmod 664 /var/www/html/device-cache.json /var/www/html/fabric-scan-cache.json \
       /var/www/html/discovery-cache.json /var/www/html/inventory.json \
    && printf '{}\n' > /var/lib/nfa/ai/analysis.json \
    && printf '[]\n' > /var/lib/nfa/ai/learnings.json \
    && printf '{}\n' > /var/lib/nfa/ai/analysis-snapshot.json \
    && chown nfa:www-data /var/lib/nfa/ai/*.json \
    && chmod 660 /var/lib/nfa/ai/*.json

# Copy entrypoint
COPY docker/docker-entrypoint.sh /docker-entrypoint.sh
RUN chmod +x /docker-entrypoint.sh

# On a Cumulus switch the entrypoint runs the services inside the management
# VRF. nfa-vrf runs a command in that same VRF; it is a plain pass-through
# everywhere else.
COPY --chown=root:root docker/nfa-vrf /usr/local/bin/nfa-vrf
# The readiness probes of the documented update steps run curl through
# `docker exec`, which starts outside that VRF; this curl joins it first.
COPY --chown=root:root docker/curl-vrf /usr/local/bin/curl
RUN chmod 0755 /usr/local/bin/nfa-vrf /usr/local/bin/curl

# NetAgent is no part of the image: Setup installs it from its archive into the
# volume on /home/nfa/netagent. This keeps it running where no systemd does.
# openpyxl, rich and websocket-client above are the packages it can use.
COPY --chown=root:root docker/nfa-netagent-service /usr/local/libexec/nfa-netagent-service
RUN chmod 0755 /usr/local/libexec/nfa-netagent-service

# Setup → Update NFA puts the files of a newer release into the container it
# runs in and starts the container again; docker/inplace-update.py does that,
# and docker/app-layout.sh of the release lays its files out as the steps
# above do. The image itself stays what it is: these two files say which one
# that was. A release that needs more of its image than this one has (a
# package, another base) carries a higher docker/IMAGE_LEVEL and is refused.
COPY --chown=root:root docker/inplace-update.py /usr/local/libexec/nfa-inplace-update.py
RUN chmod 0755 /usr/local/libexec/nfa-inplace-update.py
COPY --chown=root:root docker/IMAGE_LEVEL /usr/local/share/nfa/image-level
COPY --chown=root:root VERSION /usr/local/share/nfa/image-version

EXPOSE 80 2033

# Full-chain health probe: nginx -> fcgiwrap -> CGI. auth-api action=check is
# deliberately session-exempt and answers 200 {"authenticated": false} without
# a cookie, so a JSON body proves fcgiwrap serves CGI behind nginx. Probing
# 127.0.0.1:80 (or NFA_HTTP_PORT, where the listener was moved) works in both
# bridge and host-network compose modes. Docker
# starts the probe outside the services' VRF, where their loopback listener is
# not reachable, so it goes through nfa-vrf.
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=3 \
    CMD nfa-vrf curl -fsS "http://127.0.0.1:${NFA_HTTP_PORT:-80}/auth-api?action=check" -w '%{http_code}:%{exitcode}' | /usr/bin/python3 -I -c 'import json,sys; s=sys.stdin.buffer.read(); sys.exit(0 if s.endswith(b"200:0") and type(json.loads(s[:-5]).get("authenticated")) is bool else 1)' 2>/dev/null || exit 1

ENTRYPOINT ["/docker-entrypoint.sh"]
