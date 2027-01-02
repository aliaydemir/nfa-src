# Docker deployment guide

This guide covers NFA monitoring, persistence, DHCP/ONIE provisioning,
streaming telemetry, updates, rollback boundaries, and removal with Docker.
For native Linux installation and application features, see the
[main README](README.md).

## Contents

- [Quick start](#quick-start)
- [Host-network monitoring with host-managed config](#host-network-monitoring-with-host-managed-config-advanced)
- [Persistent deployment](#persistent-deployment)
- [First-time setup](#first-time-setup)
- [HTTPS](#https)
- [DHCP/ONIE provisioning](#dhcponie-provisioning)
- [Ansible integration](#ansible-integration)
- [NetAgent](#netagent)
- [Updating](#updating)
  - [Docker host updater](#docker-host-updater)
- [Building and checking an image](#building-and-checking-an-image)
- [Streaming telemetry](#streaming-telemetry)
- [Removing NFA completely](#removing-nfa-completely)
- [File transfer and shell access](#file-transfer-and-shell-access)
- [Useful Docker commands](#useful-docker-commands)



## Quick start

Download the pre-built NFA image for the CPU architecture of the destination
host, or build it from a reviewed NFA checkout.

The examples use `sudo` for a typical Linux Docker Engine; omit it when the
Docker CLI already runs as your user, as is usual with Docker Desktop.

A block with a `set -Eeuo pipefail` line at its top is a script: save it to a
file and run it with `bash <file>`. Pasted into a login shell, its `set` and
`exit` lines act on that shell, and the next failing command closes the
session.

### Three examples

With the image loaded ([Download the image](#download-the-image), then
[Verify and load the image](#verify-and-load-the-image)), one command starts
NFA. The three examples differ in what is on Docker volumes, which decides
what is left when the container is created again and whether NFA can be
updated from inside it:

| Example | Left when the container is created again | [Update NFA from inside](#from-inside-the-container) |
| --- | --- | --- |
| 1. Minimum | Nothing | No, the step refuses |
| 2. Settings on volumes | Settings, system settings, SSH keys | Yes |
| 3. Everything on volumes | Those, and results, backups and job state | Yes |

All three publish the web UI on port 8080 of the host and leave DHCP off.
Open `http://<docker-host>:8080` afterwards and go on with
[First-time setup](#first-time-setup); [On a Linux server](#on-a-linux-server)
has more on the port, IPv6 and a host that runs another web server.

**1. Minimum**, to look at NFA. Everything is inside the container:

```bash
sudo docker run -d --name nfa \
  --privileged \
  --restart unless-stopped \
  -p 0.0.0.0:8080:80 \
  -e NFA_DHCP_MODE=disabled \
  -e DHCP_AUTOSTART=false \
  nfa:latest
```

**2. Settings on volumes**, the least that **Setup → Update NFA** asks for:

```bash
sudo docker run -d --name nfa \
  --privileged \
  --restart unless-stopped \
  -p 0.0.0.0:8080:80 \
  -e NFA_DHCP_MODE=disabled \
  -e DHCP_AUTOSTART=false \
  -v nfa-app-config:/home/nfa/nfa/config \
  -v nfa-system-config:/home/nfa/nfa/system-config \
  -v nfa-ssh:/home/nfa/.ssh \
  nfa:latest
```

`nfa-app-config` holds the inventory and the settings of Setup, and is the
volume the update from inside asks for. `nfa-system-config` holds
`/etc/nfa.conf` and the DHCP files, `nfa-ssh` the SSH keys for the switches.
Results, configuration backups and job state stay inside the container: a
restart and an update from inside leave them, `docker rm` does not. Setup
names the results in the warning at its top.

**3. Everything on volumes**, for a deployment that stays. It is the command
of [Persistent deployment](#persistent-deployment), which says what each
volume holds:

```bash
sudo docker run -d --name nfa \
  --privileged \
  --restart unless-stopped \
  -p 0.0.0.0:8080:80 \
  -e NFA_DHCP_MODE=disabled \
  -e DHCP_AUTOSTART=false \
  -v nfa-data:/home/nfa/nfa/monitor-results \
  -v nfa-lldp-data:/home/nfa/nfa/lldp-results \
  -v nfa-alert-state:/home/nfa/nfa/alert-states \
  -v nfa-lldp-jobs:/var/lib/nfa/lldp-jobs \
  -v nfa-assets-jobs:/var/lib/nfa/assets-jobs \
  -v nfa-upgrade-jobs:/var/lib/nfa/upgrade-jobs \
  -v nfa-ai-state:/var/lib/nfa/ai \
  -v nfa-provision-jobs:/var/lib/nfa/provision-jobs \
  -v nfa-provision-state:/var/lib/nfa/provision-state \
  -v nfa-dhcp-state:/var/lib/dhcp \
  -v nfa-configs:/var/www/html/configs \
  -v nfa-hstr:/var/www/html/hstr \
  -v nfa-generated-configs:/var/www/html/generated_config_folder \
  -v nfa-provision-files:/var/www/html/provision-uploads \
  -v nfa-system-config:/home/nfa/nfa/system-config \
  -v nfa-app-config:/home/nfa/nfa/config \
  -v nfa-ssh:/home/nfa/.ssh \
  -v nfa-ansible:/home/nfa/ansible \
  -v nfa-netagent:/home/nfa/netagent \
  nfa:latest
```

**With NetAgent.** [NetAgent](#netagent), the AI agent, is not part of the
image: **Setup → NetAgent** installs it into the container, which then starts
it. A container that is to run it publishes NetAgent's web UI (port 8787) and
keeps NetAgent on a volume. Added to the second example, that is one `-p` and
one `-v` line:

```bash
sudo docker run -d --name nfa \
  --privileged \
  --restart unless-stopped \
  -p 0.0.0.0:8080:80 \
  -p 0.0.0.0:8787:8787 \
  -e NFA_DHCP_MODE=disabled \
  -e DHCP_AUTOSTART=false \
  -v nfa-app-config:/home/nfa/nfa/config \
  -v nfa-system-config:/home/nfa/nfa/system-config \
  -v nfa-ssh:/home/nfa/.ssh \
  -v nfa-netagent:/home/nfa/netagent \
  nfa:latest
```

The third example has the volume already and takes the `-p 0.0.0.0:8787:8787`
line alone. Then upload `netagent.tar.gz` under **Setup → NetAgent**; once it
runs, its web UI is at `http://<docker-host>:8787`. Without the volume
NetAgent is lost when the container is created again, and without the port
its web UI cannot be reached from outside.

A container of the first example that is to keep what it has is moved to
volumes by the [Docker host updater](#docker-host-updater), also when it
already runs the newest image.

### Download the image

Every image archive is published with its checksum file:

| Architecture | Image archive | Checksum |
| --- | --- | --- |
| amd64: x86_64 Linux servers, Cumulus switches | <https://aliaydemir.com/nfa-amd64.tar.gz> | <https://aliaydemir.com/nfa-amd64.tar.gz.sha256> |
| arm64: Apple Silicon Mac, Ampere, Raspberry Pi | <https://aliaydemir.com/nfa-arm64.tar.gz> | <https://aliaydemir.com/nfa-arm64.tar.gz.sha256> |

Download both files into one directory, on the destination host or on a
machine that reaches the internet:

```bash
cd ~
curl -fLO https://aliaydemir.com/nfa-amd64.tar.gz
curl -fLO https://aliaydemir.com/nfa-amd64.tar.gz.sha256
```

The image runs with host-level privileges. The checksum file comes from the
same site as the archive: it shows that the download is complete and
undamaged, not who built the image. Where that is not enough, build the image
yourself.

### Or build the image

Use a trusted Docker machine with the same CPU architecture as the
destination host, and transfer the image archive and its checksum together.
From the root of a reviewed checkout:

```bash
./docker/docker-build.sh
scp ~/nfa-amd64.tar.gz ~/nfa-amd64.tar.gz.sha256 user@host:~/
```

The build also loads `nfa:latest` on the builder, so a local deployment can
proceed directly to the run command. See [Building and checking an image](#building-and-checking-an-image).

### Verify and load the image

The examples use amd64 for x86_64 Linux servers and Cumulus switches. For an
ARM64 destination, use `nfa-arm64.tar.gz` and its matching `.sha256` file.
On the destination host, verify and load the image:

```bash
cd ~
sha256sum -c nfa-amd64.tar.gz.sha256 && sudo docker load -i nfa-amd64.tar.gz
```

On macOS use `shasum -a 256 -c nfa-amd64.tar.gz.sha256` for verification.
The archive holds the image as `nfa:latest` and under its version, which
`sudo docker image ls nfa` lists after the load.

### On a Linux server

The [three examples](#three-examples) use bridge networking: it publishes the
web UI on a host port of your choosing, which keeps the container's other
services unreachable from the network. A shell in the running container:

```bash
sudo docker exec -it -u nfa nfa bash
```

Open `http://<docker-host>:8080` from a workstation on the management network.

The web API uses twelve CGI workers by default. Set `-e NFA_FCGI_WORKERS=20`
on `docker run`, or add `- NFA_FCGI_WORKERS=20` under `environment:` in
`docker/docker-compose.yml` (in the provisioning file `NFA_FCGI_WORKERS: "20"`),
to change the pool size (1–32). The watchdog restores the pool
if its master or workers exit. This setting is separate from device collection
parallelism; increasing it allows more requests and can increase memory use.
The **Commands** page and the Verify step of **Fabric Migration** run three
device commands at a time. With 1 to 3 workers one user of them can occupy the
whole pool; a request for `/configs/`, `/hstr/` or `/monitor-results/` then
waits for its login check, and gets HTTP 500 when no worker has answered it
within 60 seconds (see [login-protected paths](README.md#login-protected-paths)).

The container runs in UTC. `-e TZ=Europe/Istanbul` on `docker run`, or
`sudo env TZ=Europe/Istanbul docker compose ...`, sets the time zone of the messages
and the schedule: the summaries of 09:00 and 17:00 come at these hours of that zone.
The pages show the clock of your browser. With `-v /etc/localtime:/etc/localtime:ro`
it is the zone of the host, but the [Docker host updater](#docker-host-updater) refuses
a container with a mount of its own: `TZ` is the better way. An image from before NFA
0.1.87 has no time zone data, also when NFA in it was updated from inside: there it
stays UTC, and the start-up log says so.

Management networks frequently permit SSH to the host but block HTTP, so the
page never loads even though the container is healthy. Forward the port through
the SSH session you already have and open the UI locally instead:

```bash
ssh -L 8080:127.0.0.1:8080 admin@docker-host-IP
```

Then browse `http://127.0.0.1:8080`. The `127.0.0.1` in that command is resolved
on the Docker host, so the forward reaches the published port over the host's own
loopback and needs no firewall change. Publish with `-p 127.0.0.1:8080:80`
instead when the tunnel should be the only way in.

#### Switches or administrators in 172.17.0.0/16

Docker takes `172.17.0.0/16` for its default bridge network, and the ranges behind it for
further ones. What has an address there and lies behind a router is not reached any more from
the moment on in which Docker starts: not a switch from the container or the host, and not the
host from the computer of an administrator. Give Docker ranges that your site does not use, in
`/etc/docker/daemon.json`, best before it is installed:

```json
{"bip": "192.168.250.1/24", "default-address-pools": [{"base": "192.168.251.0/24", "size": 26}]}
```

With a Docker that runs already, `sudo systemctl restart docker` puts the default bridge into the
new range and restarts its containers; a network that somebody has created keeps its range until
it is created again.

#### IPv6 management network

Docker's default bridge network gives a container no IPv6 address. Switches
whose management addresses are IPv6 are then out of reach, and a ping from
the container answers `Network is unreachable` (put the address of one of
your switches in place of `2001:db8::1`):

```bash
sudo docker exec nfa ping -6 -c 2 2001:db8::1
```

Create a Docker network with IPv6 once and attach the running container to
it. The container is not created again and keeps its data and its published
port:

```bash
sudo docker network create --ipv6 --subnet fd00:6e66:6100::/64 nfa-v6
sudo docker network connect nfa-v6 nfa
```

Any unused `/64` of `fd00::/8` serves as the subnet. The container's traffic
leaves with the IPv6 address of the host, which needs Docker's `ip6tables`
support; current Docker Engine releases have it on by default. The attachment
survives a restart of the container. A container that was created again has to
be attached again with the `network connect` line. The
[Docker host updater](#docker-host-updater) refuses a container on two
networks: before it, run `sudo docker network disconnect nfa-v6 nfa`.

The host forwards the container's traffic, so IPv6 forwarding is on
afterwards. Linux accepts router advertisements on an interface that
forwards only with `accept_ra=2`. Where the host learns its own IPv6 routes
from router advertisements, check before and after that they are still
refreshed: the `expires` value of a route has to go up again, not only count
down.

```bash
ip -6 route show | grep 'proto ra'
```

#### Next to another web server

Bridge networking needs a free host port only, as above. With host networking
the container shares the host's addresses, IPv6 included, and needs no Docker
network of its own, but nginx then listens on the host's port 80. Where
another web server holds that port, `NFA_HTTP_PORT` moves the listener:

```bash
sudo docker run -d --name nfa \
  --privileged \
  --restart unless-stopped \
  --network host \
  -e NFA_HTTP_PORT=8080 \
  -e CONSOLE_PTY_PORT=18765 \
  -e NFA_DHCP_MODE=disabled \
  -e DHCP_AUTOSTART=false \
  nfa:latest
```

The web UI is then on `http://<host>:8080`, and the health probe and an
`NFA_HTTPS_PORT` listener follow the port. `CONSOLE_PTY_PORT` is needed where
loopback TCP/8765 is taken, as it is next to a native LLDPq or NFA
installation. A value that is no port, or a port that is already in use,
stops the start with one `ERROR:` line in `docker logs nfa`. ONIE and ZTP
clients fetch from port 80, so `NFA_HTTP_PORT` cannot be combined with
`NFA_DHCP_MODE=host`.

### On a Cumulus switch

Docker's bridge networking is not always usable on a switch. Depending on how
the platform manages netfilter, the container starts and reports healthy while
receiving no address and publishing no port, so `-p` leads nowhere and nothing
answers. Share the host network instead.

One port has to move first: the console bridge listens on TCP/8765, which
Cumulus already serves its own NVUE REST API on. Without `CONSOLE_PTY_PORT` the
entrypoint stops at `console port 127.0.0.1:8765 is already owned by another process` and the restart policy turns that into a crash loop.
Only a switch whose API was bound to one other address
(`nv set system api listening-address <address>`) leaves loopback TCP/8765
free; the image starts there without the variable, and setting it does no
harm.

```bash
sudo docker run -d --name nfa \
  --privileged \
  --restart unless-stopped \
  --network host \
  -e CONSOLE_PTY_PORT=18765 \
  -e NFA_DHCP_MODE=disabled \
  -e DHCP_AUTOSTART=false \
  nfa:latest
```

The web UI is now on the switch's own **TCP/80**, not 8080, and that host port
must be free. Confirm the start before looking for the page, because the entrypoint
runs for some seconds before nginx is the last service to come up:

```bash
sleep 30
sudo docker logs nfa 2>&1 | grep -E 'VRF|ready|ERROR'
sudo ip vrf exec mgmt curl -sS --max-time 5 -o /dev/null -w 'HTTP %{http_code}\n' http://127.0.0.1/
```

The last command fits the normal case, where the log says the services run
inside the management VRF. Where it says they stay in the default VRF, run the
same `curl` without `sudo ip vrf exec mgmt`.

#### Management VRF

On Cumulus the management network is a separate VRF (`mgmt`), and a
host-network container starts outside it. The entrypoint detects the VRF and
re-runs itself inside it with `ip vrf exec`, so every NFA service reaches the
devices through the management interface. The start-up log says so, once at
the top and again next to the ready message:

```text
✓ mgmt VRF detected (table 1001) — services run inside it
```

What follows from that:

- The web UI and the container's SSH service listen in the management VRF
  only. They answer on the switch's management address, not on its in-band
  addresses, which is why the check above runs `curl` through `ip vrf exec`.
  For the SSH tunnel below, connect to the switch's management address.
- All traffic of the services, IPv6 included, leaves through the management
  VRF.
- Commands started with `docker exec` begin outside the VRF. An interactive
  `bash` and the `nfa`, `get-conf`, `send-cmd`, `pping` and `curl` commands
  move themselves in (`pping` needs no `-v mgmt` here); prefix anything else
  that needs the network, or the services' own `127.0.0.1` listeners, with
  `nfa-vrf`, for example
  `sudo docker exec -u nfa nfa nfa-vrf ping -c 1 <device>`. For a user
  other than root the move goes through `sudo`, which drops variables given
  with `docker exec -e`; put them behind the helper instead:
  `nfa-vrf env https_proxy=<proxy> <command>`.
- Restart NFA with `sudo docker restart nfa`, not by restarting a service
  through `docker exec`: a service started that way runs outside the VRF.
  Restart it as well after the `mgmt` VRF itself was taken down and brought
  back. The container does not restart by itself: while its services run
  inside the VRF, its watchdog logs one line per change, beginning
  `CRITICAL: the mgmt VRF was re-created` or
  `CRITICAL: the mgmt VRF device the services were started in`, and ending
  with the restart command. Look for it with
  `sudo docker logs nfa 2>&1 | grep CRITICAL`.
- Entering the VRF needs `--privileged`, and the entrypoint first checks
  that a `127.0.0.1` connection works inside the VRF, because the services
  talk to each other that way. It needs `127.0.0.1` on the VRF device and
  the `l3mdev` rule ahead of the `local` rule in `ip rule show` (Cumulus sets
  up `mgmt` like that), and a host firewall that does not drop loopback
  traffic on the `mgmt` device. When a check fails the log carries a one-line
  `⚠ mgmt VRF not entered` warning with the reason, NFA stays in the
  default VRF, and devices that are reachable only through the management
  VRF stay out of reach. NFA never changes the switch's routing to
  compensate.
- The same applies to any other host that has a VRF named `mgmt`. Where
  NFA has to work in the default VRF instead (devices reached in-band, or
  DHCP/ONIE clients on an in-band interface), start it with
  `-e NFA_ENTER_MGMT_VRF=no`. With Compose, add
  `NFA_ENTER_MGMT_VRF: "no"` to the service's `environment:`; the stock
  Compose files do not take this variable from the shell.

> **Switches that ran LLDPq:** affected LLDPq images made the management
> network reachable by adding a routing rule on the switch itself
> (`100: from all lookup mgmt`); their start-up log says `outbound via mgmt`
> instead of the line above. That rule also captures the switch's own IPv4
> lookups: the switch stops answering ARP and ping on every in-band IPv4
> address (SVIs, loopback) and its BGP sessions with numbered IPv4 neighbors
> go down, while BGP unnumbered sessions and all links stay up.
> Stopping or removing the container does not remove the rule. A reboot does,
> and an older container adds it again at every start.
>
> LLDPq images from 2.2.3 (built on or after 2026-02-11) through 4.2.4
> add the rule. LLDPq 4.2.5 fixed this issue. NFA 0.1.0 includes that fix.
> Check the switch for the rule with the first command below. To check the
> logs of the affected container, run `sudo docker logs lldpq 2>&1 | grep -m1 'outbound via mgmt'`
> using its actual container name.
>
> The current image removes the rule when it starts with host networking and
> `--privileged`. Where it shares the host network but may not change routing
> rules, as without `--privileged`, it finds the rule and leaves it in place:
> the log then carries a one-line `⚠` warning with the command to run on the
> host. With bridge networking it does not see the switch's rules at all. To
> clear the rule by hand, stop the old container first so that it cannot add
> the rule back (a stopped container keeps its data):
>
> ```bash
> ip -4 rule show | grep '^100:'    # affected: one line, "100: from all lookup mgmt"
> sudo docker stop lldpq             # use the affected container name
> sudo ip -4 rule del pref 100 table "$(ip vrf show mgmt | awk '{print $2}')"
> ip -4 rule show | grep '^100:'    # prints nothing once the rule is gone
> ```
>
> Run the delete only when the first command printed exactly that one line
> (on a host that has no name for the table it ends in the table number, for
> example `lookup 1001`); if another pref-100 rule uses the same table, review
> the rules first. A container that already runs the current image never adds
> the rule: leave it running and skip the `docker stop` line. Otherwise
> replace the container with the current image instead of starting the old
> one again.

Direct access then needs the control-plane ACL to permit the port; an SSH tunnel
does not, because its traffic arrives on the SSH port, but the switch's SSH
server has to permit forwarding (see below). Pick an unused rule ID and review
the pending NVUE diff before applying:

```bash
rule=200
web_port=80
nv set acl acl-default-whitelist rule "$rule" match ip tcp dest-port "$web_port"
nv set acl acl-default-whitelist rule "$rule" action permit
nv config diff
# Run only if the diff contains no unrelated pending changes:
nv config apply -y
```

Where the web UI is served over HTTPS as well (`NFA_HTTPS_PORT`, see
[HTTPS](#https)), the rule has to permit that port instead of, or besides, 80:
run the block with `web_port` set to it, and with a rule ID of its own when
both ports are to be reachable.

Where HTTP is blocked, tunnel to that port instead and browse
`http://127.0.0.1:8080` as before:

```bash
ssh -L 8080:127.0.0.1:80 cumulus@cumulus-sw-mgmt
```

The tunnel depends on the switch's SSH server permitting TCP forwarding, which
an NVUE-managed switch may not: on Cumulus Linux 5.18.0 the `sshd_config` that
NVUE generates sets `AllowTcpForwarding no`, and that release has no NVUE
setting for it. The SSH login then still succeeds, but the page does not load
and the SSH client prints `open failed: administratively prohibited`. Check on
the switch:

```bash
sudo sshd -T | grep -i allowtcpforwarding
```

Where that prints `allowtcpforwarding no`, use the ACL rule above and narrow it
to the workstation's prefix as shown under
[First-time setup](#first-time-setup); a management network that blocks HTTP
has to permit the port as well.

The bridge/port-mapping command in the first block is portable across Linux and
Docker Desktop; the host-network variant is Linux only. Docker Desktop 4.34+
also offers opt-in host networking at Layer 4, but it still cannot provide
NFA's physical-L2 DHCP/ONIE service. Use the dedicated Linux provisioning mode
below for that workflow. See Docker's
[host-network driver documentation](https://docs.docker.com/engine/network/drivers/host/).

> **Critical security boundary:** the image runs with `--privileged`. Use
> `docker exec` for a shell in it. An SSH service of its own (TCP/2033) is off
> since NFA 0.1.88 and starts only with `NFA_SSHD=yes`: its `nfa` user has passwordless sudo and
> gets the password `nfa`, which everybody knows, with every start. Every other
> container on the same bridge reaches it, also when the port is not published, and
> with host networking the whole network does. On a switch permit only the web
> port in the control-plane ACL.
> The web defaults are `admin/admin` and `operator/operator`; change
> both immediately under **Setup → Users**. The login page also offers
> **Cable Check**: the LLDP, Matrix, Link Flap, BER and Hardware views and the LLDP
> check, without a login, to anyone who reaches the page; where that is not
> wanted, switch it off under **Setup → Run NFA → Cable Check** (see
> [cable check](README.md#cable-check)). The reports are open to other programs
> without a login, too, until you clear the box under **Setup → Run NFA → Exports**
> (see [close the exports](README.md#close-the-exports)). Do not submit login or switch
> credentials over plaintext HTTP on an untrusted or routed network. A port
> published on every interface as shown above is open to everybody who reaches
> the host: Docker forwards it past `ufw` and the `INPUT` rules of the host. So
> restrict it to trusted management sources in front of the host or in the
> chain `DOCKER-USER`, or bind the
> publish to loopback and use the SSH tunnel, or serve the UI over
> [HTTPS](#https), or put NFA behind a TLS reverse proxy.

`NFA_SSHD` is read when the container is created. `yes`, `true`, `on` or `1`
(in any case) start the SSH service; without the variable, with it empty or
with `no`, `false`, `off` or `0` it is off, and any other value leaves it off with a one-line `⚠`
warning. With `docker run` pass `-e NFA_SSHD=yes`. With Compose, uncomment
the `NFA_SSHD` line under `environment:` in the Compose file; the stock
files do not take this variable from the shell. The start-up log says which:

```text
  sshd: not started (only with NFA_SSHD=yes)
  SSH: off (only with NFA_SSHD=yes); use 'docker exec' for a shell
```

`docker exec`, including `-u nfa`, and the container's own cron jobs work
as before; `sudo docker exec nfa passwd -S nfa` shows `L` for the locked
password. With host networking only TCP/80 (and the loopback
`CONSOLE_PTY_PORT`) of the host then has to be free.

The commands above run NFA in **non-persistent monitoring mode** for
evaluation, except those with `-v` lines. Recreating such a container loses
configuration, SSH keys, and results. Use a persistent deployment below before
entering real inventory or device credentials. DHCP/ONIE provisioning is
disabled unless the explicit Linux host-network mode is selected.

### Removing the evaluation container

Because this container keeps nothing outside itself, removing it and its image
leaves the host as it was. The one exception is a Cumulus switch that ran an
older image with host networking: see the note under
[Management VRF](#management-vrf) for the routing rule those images left
behind.

```bash
sudo docker rm -f nfa
sudo docker image ls nfa      # the image has two names: latest and its version
version=0.1.85                # the version listed there
sudo docker rmi nfa:latest "nfa:$version"
```

Anything created on the switch by hand still has to be undone separately, such
as the control-plane ACL rule above:

```bash
rule=200                      # the rule ID chosen for it above
nv unset acl acl-default-whitelist rule "$rule"
nv config diff
# Run only if the diff contains no unrelated pending changes:
nv config apply -y
```

A persistent or Compose deployment stores data in named volumes that survive
`docker rm`, so use [Removing NFA completely](#removing-nfa-completely)
instead of the two commands above.

## Host-network monitoring with host-managed config (advanced)

The following normalized example documents a pattern used in an existing
deployment: the container uses the host network, keeps monitoring/AI/Provision
state in named volumes, and treats individual files under a host config
directory as the configuration source of truth.

Use this only with Linux Docker Engine, when direct host-network reachability
is required and the host firewall/ACL restricts access. `network_mode: host`
exposes the NFA web service on host TCP/80; there is no Docker port-publishing
boundary, and the host port must be free. With `NFA_SSHD: "yes"` the container's
SSH service takes TCP/2033 of the host as well. This monitoring example explicitly keeps
DHCP disabled—use the dedicated provisioning Compose file for physical-L2
DHCP/ONIE.

The console bridge also binds host loopback TCP/8765, which Cumulus Linux
already uses for its own NVUE REST API. Sharing the host network on a switch
therefore fails at startup with `console port 127.0.0.1:8765 is already owned by another process`, and the restart policy turns that into a crash loop. Move the
bridge to a free port with `CONSOLE_PTY_PORT`; the entrypoint repoints the web
console route to match, so nothing else needs changing:

```yaml
    environment:
      CONSOLE_PTY_PORT: "18765"
```

On a switch the services also move into the management VRF at start-up; what
that means for the web UI, `docker exec` and older images is described under
[Management VRF](#management-vrf).

Set the host config directory and create the two externally managed volumes
before the first start:

```bash
export NFA_CONFIG_DIR=/home/ubuntu/nfa/configs

for file in id_ed25519 id_ed25519.pub devices.yaml topology.dot \
            topology_config.yaml nfa-users.conf nfa.conf; do
  test -f "$NFA_CONFIG_DIR/$file" ||
    echo "Missing, create it before the start: $NFA_CONFIG_DIR/$file" >&2
done

chmod 600 "$NFA_CONFIG_DIR/id_ed25519"
chmod 644 "$NFA_CONFIG_DIR/id_ed25519.pub"
sudo docker volume create nfa-data
sudo docker volume create nfa-provision-state
```

`compose.yaml`:

```yaml
services:
  nfa:
    image: nfa:latest
    container_name: nfa
    network_mode: host
    privileged: true
    restart: unless-stopped
    environment:
      TZ: "${TZ:-UTC}"
      NFA_DHCP_MODE: disabled
      DHCP_AUTOSTART: "false"
    volumes:
      - nfa-data:/home/nfa/nfa/monitor-results
      - nfa-provision-state:/var/lib/nfa/provision-state
      - nfa-ai-state:/var/lib/nfa/ai
      - "${NFA_CONFIG_DIR:?Set NFA_CONFIG_DIR}/id_ed25519:/home/nfa/.ssh/id_ed25519"
      - "${NFA_CONFIG_DIR:?Set NFA_CONFIG_DIR}/id_ed25519.pub:/home/nfa/.ssh/id_ed25519.pub"
      - "${NFA_CONFIG_DIR:?Set NFA_CONFIG_DIR}/devices.yaml:/home/nfa/nfa/devices.yaml"
      - "${NFA_CONFIG_DIR:?Set NFA_CONFIG_DIR}/topology.dot:/var/www/html/topology.dot"
      - "${NFA_CONFIG_DIR:?Set NFA_CONFIG_DIR}/topology_config.yaml:/var/www/html/topology_config.yaml"
      - "${NFA_CONFIG_DIR:?Set NFA_CONFIG_DIR}/nfa-users.conf:/etc/nfa-users.conf"
      - "${NFA_CONFIG_DIR:?Set NFA_CONFIG_DIR}/nfa.conf:/etc/nfa.conf"

volumes:
  nfa-data:
    external: true
    name: nfa-data
  nfa-ai-state:
    name: nfa-ai-state
  nfa-provision-state:
    external: true
    name: nfa-provision-state
```

Start and inspect:

```bash
sudo env NFA_CONFIG_DIR="$NFA_CONFIG_DIR" TZ="${TZ:-UTC}" \
  docker compose -f compose.yaml up -d
sudo env NFA_CONFIG_DIR="$NFA_CONFIG_DIR" \
  docker compose -f compose.yaml ps
sudo docker logs --tail 100 nfa
```

Important boundaries of this reduced layout:

- all host files are writable bind mounts; startup normalizes several
ownership/mode values (especially SSH keys and user/config files), which can
change numeric ownership or permissions on the host
- `devices.yaml` and topology direct mounts retain the journaled compatibility
path because `nfa-provision-state` is a real volume
- direct `/etc/nfa.conf` and `/etc/nfa-users.conf` mounts are legacy
host-managed files; atomic UI changes to runtime settings/users may be
refused. Use `nfa-system-config` and `nfa-app-config` from the recommended
persistent deployment when the web UI should own those files
- the mounted `nfa.conf` must already contain valid `NFA_DIR`, `NFA_USER`,
`WEB_ROOT`, `NFA_HOSTNAME`, `AUTO_BASE_CONFIG`, `AUTO_ZTP_DISABLE` and
`AUTO_SET_HOSTNAME` assignments; startup fails closed rather than
completing a host-owned file
- only monitor results, AI state and Provision recovery state survive
recreation here. Active login sessions, LLDP results, alert deduplication,
job queues, collected configs/history, uploaded images and generated files
are not persisted
- Compose external volumes must already exist; a missing bind source must not
be allowed to become a host directory accidentally

Use the same `compose.yaml` and `NFA_CONFIG_DIR` for every update, rollback
and removal. `docker compose down -v` does not remove the two external volumes
(`nfa-data`, `nfa-provision-state`); delete them explicitly only after
backing up anything that must survive.

When adapting the rollback-safe [Compose update procedure](#compose-deployments),
set `compose_file=compose.yaml` and include
`"NFA_CONFIG_DIR=$NFA_CONFIG_DIR"` in its `compose_env` array. Do not
switch this deployment to the stock Compose file during an update.

For a new deployment where NFA should manage configuration and all runtime
state, prefer the complete named-volume Compose stack below.

## Persistent deployment

A container started without volumes, like the first example in Quick start,
keeps its settings, SSH keys and results only inside itself: creating it again
by hand discards them. The [Docker host updater](#docker-host-updater) moves
them to volumes. Setup shows a warning at its top while that is
so, and names what has no volume.



### Direct `docker run`

The following bridge-network monitoring deployment survives container
recreation and does not publish the internal SSH service:

```bash
sudo docker run -d --name nfa \
  --privileged \
  --restart unless-stopped \
  -p 0.0.0.0:8080:80 \
  -e NFA_DHCP_MODE=disabled \
  -e DHCP_AUTOSTART=false \
  -v nfa-data:/home/nfa/nfa/monitor-results \
  -v nfa-lldp-data:/home/nfa/nfa/lldp-results \
  -v nfa-alert-state:/home/nfa/nfa/alert-states \
  -v nfa-lldp-jobs:/var/lib/nfa/lldp-jobs \
  -v nfa-assets-jobs:/var/lib/nfa/assets-jobs \
  -v nfa-upgrade-jobs:/var/lib/nfa/upgrade-jobs \
  -v nfa-ai-state:/var/lib/nfa/ai \
  -v nfa-provision-jobs:/var/lib/nfa/provision-jobs \
  -v nfa-provision-state:/var/lib/nfa/provision-state \
  -v nfa-dhcp-state:/var/lib/dhcp \
  -v nfa-configs:/var/www/html/configs \
  -v nfa-hstr:/var/www/html/hstr \
  -v nfa-generated-configs:/var/www/html/generated_config_folder \
  -v nfa-provision-files:/var/www/html/provision-uploads \
  -v nfa-system-config:/home/nfa/nfa/system-config \
  -v nfa-app-config:/home/nfa/nfa/config \
  -v nfa-ssh:/home/nfa/.ssh \
  -v nfa-ansible:/home/nfa/ansible \
  -v nfa-netagent:/home/nfa/netagent \
  nfa:latest
```

`nfa-system-config` stores `/etc/nfa.conf`, `dhcpd.conf`, `dhcpd.hosts`
and the ISC DHCP interface setting. The entrypoint keeps their normal `/etc`
paths as symlinks. It also holds the CA of a company
(see [Behind a company proxy](#behind-a-company-proxy)). `nfa-app-config` stores inventory, lifecycle tracking,
topology, notification, login, ZTP, serial-mapping and display-alias settings;
`nfa-ssh` stores switch SSH keys, and `nfa-ansible` stores
inventory/playbooks/host and group vars.
`nfa-netagent` holds NetAgent once Setup installed it (see [NetAgent](#netagent)).
`nfa-lldp-data` stores the current LLDP validation result and
`nfa-alert-state` stores the last state of each alert, preventing
duplicate recovery/outage notifications after a container replacement.
The LLDP/Assets/Provision job volumes retain queued and resumable work,
`nfa-upgrade-jobs` retains multi-device upgrade progress,
`nfa-ai-state` retains private Ask-AI memory/analysis snapshots, and
`nfa-provision-state` retains discovery cache, DHCP desired state, scheduler
state and legacy direct-file editor recovery journals.
On first start, current images clear the inherited setgid bit on the private
`config-write-journals` child and verify it as `nfa:www-data:700`. An
immediate restart loop reporting
`could not secure persistent config-write journal directory` indicates an old
image or an incompatible bind/volume filesystem.
`nfa-dhcp-state` retains the DHCP lease database. Generated NVUE ZTP files
and uploaded OS images/ONIE aliases live in `nfa-generated-configs` and
`nfa-provision-files` respectively.
Existing direct file mounts remain readable for migration. The Setup editors
for `devices.yaml`, topology, notifications and display aliases retain a
journaled compatibility path; their crash-recovery journal lives in
`nfa-provision-state`, which must remain an actual Docker volume mount.
Changing runtime/system configuration, DHCP, lifecycle tracking or login users,
and multi-file Provision transactions require the documented configuration
directory/named volumes. Those writes fail before modifying a legacy
single-file mount and return a migration hint. The web report tree is
intentionally separate from raw monitoring data and is re-seeded from the
last-known-good source data when a container is recreated.

### Docker Compose

After loading the image from [Quick start](#quick-start), obtain the
Compose file from the source checkout and start the monitoring deployment from
that checkout directory:

```bash
git clone https://github.com/aliaydemir/nfa-src.git
cd nfa-src
sudo env NFA_PORT=127.0.0.1:8080 \
  docker compose -f docker/docker-compose.yml up -d --no-build
sudo docker compose -f docker/docker-compose.yml ps
```

This creates the volumes shown above under names of its own: Compose puts the
project name in front, `docker` after the folder of the file, so
`docker_nfa-data` and so on. What a `docker run` deployment has in `nfa-data`
is not in them. Compose labels, needed by the update and removal workflows, are
kept. Continue using the same checkout directory, `NFA_PORT` and optional
Compose project name for later operations: an `up` without `NFA_PORT` publishes
port 80 on every interface.

## First-time setup

Complete these steps over the SSH tunnel above, a source-restricted management
network, [HTTPS](#https), or a TLS reverse proxy:

1. Login as admin.
2. Either upload/activate the P2P/IPAM design on **Inventory**, preview the
   generated `devices.yaml` and click **Apply devices.yaml** below it, or open
   **Assets → Edit Devices** and enter switch hostnames/management IPs manually
   (see the [devices.yaml format](README.md#devicesyaml-format)).
3. Open **Assets → SSH Setup**.
4. Select the devices and enter their password.
5. Click **Run Setup** to generate and distribute SSH keys.
6. Retry failed devices with the appropriate password.
7. Change both default web passwords immediately under **Setup → Users**.
   Changing a password ends that user's other sessions, so a session opened
   with the default password does not outlive it.

The admin **Setup** page also provides the guided inventory → SSH keys →
topology → aliases → Ansible → notifications → run workflow; see
[guided web setup](README.md#03b-guided-web-setup-setup-page).

NFA needs only the switch hostnames and management IPs; SSH keys are
generated and distributed from the web UI. Docker deployments work on common
Linux distributions, Cumulus Linux, and Docker Desktop on macOS.

A new deployment starts with an empty inventory: `devices.yaml` holds the
`defaults:` block and `devices: {}`, and the start-up log says so.

```text
✓ devices.yaml loaded (0 devices)
  No devices defined yet — add them under Assets → Edit Devices (sample: /home/nfa/nfa/devices.yaml.example)
```

The repository's example inventory stays in the image under that path; read
it with `sudo docker exec nfa cat /home/nfa/nfa/devices.yaml.example`.
Until the first device is added, the collectors contact no address. A
scheduled run (every 10 minutes by default) ends at once: it does not mark
the reports stale and writes nothing to
`/home/nfa/nfa/monitor-failures.log`. Run by hand or from
**Setup → Run NFA**, `nfa` prints one line and exits with status 0:

```text
No devices in /home/nfa/nfa/devices.yaml yet, so nothing was collected. Add them under Assets → Edit Devices or in that file.
```

The Setup page reports that run as
`Finished — the inventory has no devices, so nothing was collected.`
A report opened from the menu says `No scan yet` until the first scan has ended.

This applies only while `devices:` is a mapping without devices, as shipped,
and no report has been published yet. A `devices.yaml` that is missing, is not
valid YAML or has no `devices:` mapping is a failed collection as before, and
so is an inventory that is emptied after a report was published: the pages
keep that report and mark the latest collection as failed. A stale mark left
by an earlier failed run stays until the first run with devices completes. A
collection started from a page (**Run Analysis**, **Refresh Assets**,
**Run LLDP Check**) is not ended early either: without devices it still ends
as failed.

The export under **Setup → Backup & Restore** leaves `devices.yaml` out of the
bundle while it has no devices (its reply lists
`devices.yaml was left out of the bundle: it has no devices.` under
`warnings`), and restoring that bundle leaves the target's inventory as it
is. The page shows that sentence after its download message. Saving an
inventory without devices, and restoring a bundle that carries one, are
refused with
`devices.yaml must contain a non-empty 'devices' mapping`.

An existing deployment keeps the inventory in its volume or config directory.
One that was created from an earlier image and never configured still holds
the example devices there and keeps polling their addresses; replace them
under **Assets → Edit Devices**.

On a Cumulus Docker host, direct access needs the control-plane ACL rule shown
in [Quick start](#quick-start). Where the management network blocks HTTP, the
SSH tunnel from that section reaches the UI without any ACL or firewall change,
provided the switch's SSH server permits TCP forwarding (the check is in that
section). To narrow direct access to one source prefix, add a source match to
the same rule:

```bash
rule=200                      # the rule ID chosen in Quick start
nv set acl acl-default-whitelist rule "$rule" match ip source-ip 10.0.0.0/24
nv config diff
# Run only if the diff contains no unrelated pending changes:
nv config apply -y
```

### Behind a company proxy

NFA needs the internet only for Slack, a cloud AI and the download of an update.
Give the container the proxy with `-e https_proxy=http://proxy.example.com:3128`.
Where the Docker client has a proxy in `~/.docker/config.json`
(`/root/.docker/config.json` for `sudo docker`), Docker does that
by itself for every new container. The container's own address is always asked
directly. List other addresses that must not go through the proxy, for example a
Prometheus or Ollama server, in `no_proxy` (`noProxy` in that file).

A proxy that looks into TLS signs with a CA of the company, and Slack or the AI
fail with `CERTIFICATE_VERIFY_FAILED`. Put that CA into the folder `ca` of the
`nfa-system-config` volume, under a name that ends in `.crt`, `.cer` or `.pem`,
and restart the container:

```bash
sudo docker cp company-ca.crt nfa:/home/nfa/nfa/system-config/ca/
sudo docker restart nfa
sudo docker logs nfa 2>&1 | grep system-config/ca
```

The folder is read at every start, so the container of the next update trusts
the CA as well. Take the file out again and restart, and it is not trusted any
more. A file may hold several certificates. The folder itself, which the first
start makes, has to belong to root.

## HTTPS

The image can serve the web UI over HTTPS in addition to HTTP. Set
`NFA_HTTPS_PORT` to a TCP port (1-65535, not 80) when the container is
created:

- `docker run`: add `-e NFA_HTTPS_PORT=8443`. With bridge networking also
  publish the port under the same number, `-p 8443:8443`, because redirects
  issued by the web server carry the container port.
- `docker/docker-compose.yml`: uncomment `- NFA_HTTPS_PORT=8443` under
  `environment:` and `- "8443:8443"` under `ports:`.
- `docker/docker-compose.provisioning.yml`: uncomment
  `NFA_HTTPS_PORT: "8443"`.

Every page then answers on that port with TLS as well. Port 80 stays plain
HTTP and is not redirected: ONIE/ZTP clients, the health check and the probes
in this guide use it. Without the variable nothing changes. The line under the
ready message reports the listener and the certificate in use:

```text
  HTTPS: container port 8443, self-signed certificate /home/nfa/nfa/system-config/tls/nfa.crt
```

```bash
sudo docker logs nfa 2>&1 | grep -E 'HTTPS|ready'
curl -k -sS -o /dev/null -w 'HTTPS %{http_code}\n' https://127.0.0.1:8443/login.html
```

On a switch run that `curl` through `sudo ip vrf exec mgmt`, as in
[Quick start](#on-a-cumulus-switch).

With host networking the port is a TCP port of the host itself and must be
free; on a switch it listens in the management VRF, like port 80, and the
control-plane ACL has to permit it (see the rule in
[Quick start](#on-a-cumulus-switch)). Choose a port such as 443 or 8443, not
one from the host's ephemeral range (`net.ipv4.ip_local_port_range`,
32768-60999 by default): the start-up check sees listening sockets only. On
Cumulus, 8765 belongs to the NVUE API.

**Your own certificate.** Mount a directory that holds `tls.crt` (PEM; the
chain may follow the certificate) and `tls.key` (PEM, no passphrase) at
`/etc/nfa-tls`, read-only if you like: `-v /path/on/host:/etc/nfa-tls:ro`,
or `- ./tls:/etc/nfa-tls:ro` in the Compose file (the folder beside that
file: `docker/tls`). As soon as one of the two
files is there, only that pair is used: if the other is missing or empty, or
the key has a passphrase, HTTPS stays off instead of falling back to a
self-signed certificate. A symbolic link counts as a file that is there. One
whose target is outside the mounted directory does not resolve in the
container (links taken from a Let's Encrypt `live/<host>` directory point
into `archive/`): that pair is supplied but unusable, so the log carries the
warning with `/etc/nfa-tls must hold both tls.crt and tls.key`, the web UI is
served over HTTP only and no self-signed pair is created. Links whose targets
are inside the mounted directory work. The container never changes these
files; keep the key readable by root only. After replacing the certificate,
run `sudo docker restart nfa`.

**Without one**, the first start creates a self-signed pair,
`/home/nfa/nfa/system-config/tls/nfa.crt` and `nfa.key` (RSA 2048,
valid 825 days, issued for the container's host name, which is the switch's
name with host networking). It is kept in the `nfa-system-config` volume;
without that volume it survives `docker restart` but not a re-created
container. A start renews it once it expires within a day; to renew it
earlier, delete the two files and restart the container. Browsers warn about
this certificate.

If HTTPS cannot be enabled, the container starts all the same and serves HTTP
only. The log then carries one line with the reason:

```text
  ⚠ HTTPS not enabled (NFA_HTTPS_PORT=8443): TCP port 8443 is already in use; the web UI is served over HTTP only
```

Other reasons are a value that is not a usable port, `/etc/nfa-tls` not
holding both files, a key with a passphrase, a certificate that could not be
created, and a configuration that nginx rejects (for example a key that does
not belong to the certificate; the line quotes nginx's message).

**Session cookie.** A login that arrives on the HTTPS port gets its session
cookie with the `Secure` flag: the browser sends it to `https://` addresses
only, so the same host opened with `http://` shows the login page. A login
over plain HTTP on port 80 gets the cookie without the flag, as before. Keep
to `https://` in a browser that has logged in over it: while it holds that
cookie, it discards the cookie of a login over `http://` to the same host
name: that login is accepted, and the login page stays and says that the
browser did not keep the session cookie. Logging out
over HTTPS removes the cookie; otherwise it stays until the browser is closed,
or for 7 days with **Remember me**. Where HTTPS is no longer served
(because `NFA_HTTPS_PORT` was removed or HTTPS could not be enabled at a later start), a browser that still
holds the `Secure` cookie can log in over `http://` only after its
session cookie for that host has been deleted or has expired.

The cookie is named after the installation: `nfa_session_` and eight
characters that the first login chooses. A browser keeps cookies per host
name, not per port. With one name for every NFA, two of them on one host (a
container published on port 8080 next to a native installation on port 80,
say) signed each other out with every login, and the other one answered
`Not authenticated`. A session that was opened under the earlier name,
`nfa_session`, stays valid until it ends.

Behind a reverse proxy that terminates TLS the container receives plain HTTP
and does not set the flag; forwarded headers are not read. Add the flag on
the proxy, with nginx 1.19.3 or later:
`proxy_cookie_flags ~^nfa_session secure;`. With the defaults of a proxy the
Console does not connect either (it needs the WebSocket at `/console-ws`), and
nginx refuses uploads over 1 MB and gives up on an answer after a minute. All
of it together:

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_cookie_flags ~^nfa_session secure;
    client_max_body_size 2g;          # an OS image
    proxy_request_buffering off;
    proxy_buffering off;
    proxy_read_timeout 300s;
}
location /console-ws {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 1d;
}
```

Legacy LLDPq 4.2.x images serve HTTP only. NFA 0.1.0 supports the HTTPS port setting.



## DHCP/ONIE provisioning

The default `docker/docker-compose.yml` uses bridge networking and is intended
for monitoring. It sets `NFA_DHCP_MODE=disabled`, so the Provision page
cannot start a DHCP server that would be isolated inside the container
network.

To serve DHCP/ONIE on a physical Layer-2 network, use the dedicated Compose
file on a **Linux Docker Engine** host. The selected IPv4 address must already
be assigned to the physical interface, and host port 80 must be free. Load the
image first, as in [Quick start](#verify-and-load-the-image):

```bash
git clone https://github.com/aliaydemir/nfa-src.git
cd nfa-src
sudo env DHCP_INTERFACE=eno1 PROVISION_SERVER_IP=192.168.100.200 \
  docker compose -f docker/docker-compose.provisioning.yml up -d --no-build
```

The Compose files come from the source checkout; they are not contained in the
image archive itself.

This explicit mode uses host networking, validates the interface/address pair
at startup, and persists the DHCP desired state. `DHCP_AUTOSTART` defaults to
`false`; save and validate the network-specific DHCP configuration in
**Provision** before starting DHCP. Do not enable DHCP by adding only
`--network host` or `NFA_DHCP_MODE=host` to an arbitrary container—the
dedicated Compose file supplies the complete guarded configuration. Docker
Desktop on macOS cannot provide this physical-L2 DHCP/ONIE mode; use it for
monitoring only.

The container keeps the distribution's `dhcpd` executable at
`/usr/sbin/dhcpd`, so syntax/version checks and the daemon retain the packaged
path and process identity. NFA daemon starts use the separate root-owned
`/usr/local/libexec/nfa-dhcpd-guard`, which rechecks Docker mode, interface,
address, syntax, and provisioning-server options immediately before start.

The single `DHCP_INTERFACE` / `PROVISION_SERVER_IP` host-network model is
unchanged by multi-pool DHCP: exactly one listen interface, one `dhcpd.conf`,
one `dhcpd.hosts` and one include. **Provision → DHCP Server** manages up to 8
pools inside that one `dhcpd.conf`. Pool 1 is the directly attached pool and its
subnet must contain an IPv4 address of `DHCP_INTERFACE`; a save that moves it off
that subnet is rejected, also while DHCP is stopped, because `dhcpd -t` performs
no network operation and cannot catch it.

Pools 2 to 8 serve clients in a different VLAN/subnet. Their broadcasts never
reach the untagged listen interface, so such a pool only works when the
gateway/SVI serving that subnet is configured with a DHCP relay (helper address)
pointing at the container host's provisioning address; `dhcpd` then selects the
pool by matching the relay's `giaddr` against that pool's sibling `subnet`
declaration. NFA does not configure and does not verify that relay—it is an
external prerequisite, and the UI never reports a verified relay state.

Provisioning is per pool and is switched by the ZTP provision URL alone. A pool
with an empty URL advertises none of option 239 (`cumulus-provision-url`),
option 72 (`www-server`) or option 114 (`default-url`); 72 and 114 drive ONIE's
network-install discovery, so they are withheld together with 239 rather than
letting an ONIE device in a non-provisioning subnet install from the NFA
server. In a new deployment the URL of pool 1 is empty as well (`ZTP: off`):
enter `http://<PROVISION_SERVER_IP>/cumulus-ztp.sh` there. Only the
configuration that `NFA_REPLACE_DHCP_CONFIG=true` writes (see below) has it.

On start, the entrypoint migrates the provisioning server reference in an
existing `dhcpd.conf` by updating only the option occurrences that are already
there, preserving each URL's scheme, port, path, query and fragment. It never
synthesises those options into a pool that has provisioning switched off, and a
configuration in which every pool has provisioning off is valid and does not
block DHCP from starting.

A `dhcpd.conf` that NFA did not write is left as it is, and the container log
says `Existing non-NFA DHCP config preserved`. `-e NFA_REPLACE_DHCP_CONFIG=true`
replaces it with NFA's own, after a validation and with a backup of the old
file. The option is for DHCP host mode (`NFA_DHCP_MODE=host`) only: with it
set in another mode the container does not start.

`/etc/default/isc-dhcp-server` is written with the `INTERFACESv4` key that
Ubuntu/Debian's `isc-dhcp-server` honours, plus an empty `INTERFACESv6`; a
legacy `INTERFACES` value is still read as a fallback.

This mode does not support configuring the relay on the gateway from NFA,
multiple DHCP listen interfaces or 802.1Q trunk mode, several IP subnets on the
same L2 (ISC `shared-network` semantics), IPv6 (`subnet6`), or a per-pool
discovery range. Only the first pool's subnet feeds the default discovery range;
add any further range to the Discovery Range field by hand. See
[DHCP Server Tab](README.md#dhcp-server-tab) for the generated configuration
shape and the save-time validation.

> **Host-network warning:** provisioning mode also exposes the container's
> plaintext web service on TCP/80, and with `NFA_SSHD: "yes"` its SSH service on TCP/2033.
> Restrict them at the host/network boundary to the exact provisioning and
> administration source ranges required. Never expose TCP/2033 publicly, and
> use a TLS-protected management path for web administration. In
> `docker/docker-compose.provisioning.yml`, `NFA_HTTPS_PORT` adds an
> [HTTPS](#https) listener; ONIE/ZTP clients keep using plain HTTP on port 80.



## Ansible integration

The image provides a pinned controller baseline (`ansible-core 2.17.14` and
`netaddr 1.3.0`), but integration is disabled by default with
`ANSIBLE_DIR=NoNe`. NFA core monitoring, DHCP/ONIE, and its own Fabric data
processing do not require downloads from Ansible Galaxy.

Collections belong to the mounted automation project. Declare them in a pinned
`requirements.yml` (or `collections/requirements.yml`) and install them into
the project's persistent `collections/` directory. This keeps core image builds
available when Galaxy is down and prevents one hardcoded collection set from
silently drifting beyond the controller version. For example, the cl-auto
automation family declares `ansible.utils >=6,<7` and `ansible.posix`; it does
not use `nvidia.nvue`, `community.general`, or `ansible.netcommon`.

A mount or file copy alone does not enable the VLAN/VRF reports or Fabric
Config/Editor/Migration/Deploy tools.

For a new persistent direct deployment, keep the `nfa-ansible` named volume
and add `ANSIBLE_DIR` to the `docker run` command:

```bash
# Add this argument to the persistent docker run command above
-e ANSIBLE_DIR=/home/nfa/ansible
```

Copy the project into that volume, normalize container ownership, then enable
the same path from **Setup → Integrate Ansible**:

```bash
sudo docker cp ~/my_ansible_project/. nfa:/home/nfa/ansible/
sudo docker exec nfa \
  chown -R nfa:www-data /home/nfa/ansible
```

Install the project's declared collections after copying it:

```bash
# Project with requirements.yml at its root
sudo docker exec -u nfa -w /home/nfa/ansible nfa \
  nfa-vrf ansible-galaxy collection install -r requirements.yml -p collections

# Use -r collections/requirements.yml instead when the project keeps it there.
```

Ansible searches `$ANSIBLE_DIR/collections` automatically in NFA-triggered
playbook runs. These run as `nfa`, with the SSH key in `/home/nfa/.ssh`. For an
offline deployment, populate the collections before copying/importing the project
instead of contacting Galaxy from the switch or isolated server. Projects needing additional controller-side Python packages
beyond the shipped baseline should build a reviewed derivative image.

The copied project survives recreation only when the container has the
`nfa-ansible` named volume (or an equivalent host bind mount) from the
persistent deployment. A Quick-start container without that mount is
ephemeral.

A host bind mount is possible, but the image recursively changes ownership of
`/home/nfa/ansible` to `nfa:www-data` at startup. On Linux that also
changes numeric ownership in the host tree. Use only a dedicated copy whose
ownership may be changed; do not bind-mount an unrelated source worktree.

See [Ansible Integration](README.md#15-ansible-integration) for the required
project structure.

## NetAgent

NetAgent, the AI agent that reads this NFA's inventory and results, is not
part of the image. **Setup → NetAgent** installs it from its archive
(`netagent.tar.gz`, kept in the NetAgent repository and made there with
`python3 make-install-archive.py`), as on a native host. What a container
adds:

- **It is kept in a volume.** The archive is unpacked into
  `/home/nfa/netagent`. NetAgent's reports are there as well, and its
  settings: `/etc/netagent` is a link into that directory. Without a volume
  on it NetAgent is lost when the container is created again, and Setup says
  so. The Compose files and the command under
  [Persistent deployment](#persistent-deployment) mount `nfa-netagent` there.
- **Its web UI answers on port 8787.** Publish it with `-p 8787:8787` (in
  Compose: the commented line under `ports:`), unless the container is on the
  network of the host. Setup links to the port NetAgent is set to; published
  on another host port, it is that port to open.
- **The container starts it.** No systemd runs in a container. The image has
  a small service instead: it starts NetAgent the way NetAgent's own unit
  says, as the `nfa` user, and starts it again whenever it ends, which is
  also what the Restart button of NetAgent's web UI relies on. After a
  failure it waits 15 seconds; after an install it starts at once. On a
  Cumulus switch NetAgent runs inside the management VRF, like the other
  services.

A new container gets both from the start: the
[three examples](#three-examples) end with the command. A container that
exists already is created again with the volume and the port: put
`-p 0.0.0.0:8787:8787` into `extra_args` of the
[migration script](#legacy-or-direct-docker-run-migration), or
uncomment the port in the Compose file and run `up` again. The
[Docker host updater](#docker-host-updater) adds the volume, but no port.

What NetAgent prints goes to a file in the container:

```bash
sudo docker exec nfa tail -n 40 /var/log/nfa/netagent.log
```

A new NetAgent starts in its setup mode. The log of the install in Setup,
and this file, show the address and the login to enter the API key with.

Not available in a container: `./netagent --update` and `./netagent --logs`
need a git checkout and the systemd journal. An upgrade is a newer archive
uploaded in Setup. **Remove service** in Setup stops NetAgent and keeps the
volume.

## Updating

**Moving to 0.1.69 from an earlier image requires a host update.** Load the
new image and recreate the container with its existing volumes. Image level 2
adds an early startup check for interrupted file replacement. If the recovery
program or update state is missing while the rollback copy is present, startup
stops to protect that copy. Keep the recovery directory intact. Inspect the
container log before attempting a restart.


A container comes to a newer NFA in one of two ways:

- **From inside the container.** **Setup → Update NFA** puts the files of the
  release into the running container and starts it again. The image stays
  what it is. See [From inside the container](#from-inside-the-container).
- **On the host.** Load the new image and recreate the container to keep
  the new version across future recreations. For a standard `docker run`
  installation, use the [Docker host updater](#docker-host-updater).
  For Compose and custom deployments, see [On the host](#on-the-host).

### Docker host updater

Run `nfa-docker-update.sh` on the **Linux host running Docker**. Where a
release needs a newer image, **Setup → Update NFA** shows **Docker Host Update
Required**; its **Copy Commands** copies the block below to the clipboard and
runs nothing on the host. In every other case, as for a container without
volumes or one of an earlier version, **0.1.50** included, use the commands
directly from this guide.

Use this procedure for a running, healthy NFA container created with `docker run`
on Linux amd64 or arm64, with host networking or the default bridge and
fixed published ports. It supports the [three examples](#three-examples)
with 0, 3 or 19 named volumes, and containers already using all 21.
For [Compose](#compose-deployments) use the Compose procedure. For bind
mounts, custom networks or other special run options, review the
[manual migration](#legacy-or-direct-docker-run-migration) and reproduce
those options explicitly.

The host needs root access, Bash, Python 3.8 or later, the Docker CLI,
`curl`, `sha256sum` and `cmp`. Back up your data and wait for collections,
provisioning and OS upgrades to finish. Allow space for the image, the
backup and any new volumes. Keep Setup and Provision idle during the update.

The following commands download the script into a private directory and
compare its checksum before running it. The default container name is
`nfa`. For another name, append `--container NAME` to the last command.
Add `--check` for a read-only inspection without downloading an image.
With or without it, the updater first names the `docker run` options it does
not carry over, such as `--memory` or `--cap-add`, and stops there.
For an update, review the plan and confirm when prompted. If the same
image and release are already running with all 21 volumes, the updater
exits without a restart.

```bash
(
  work=$(mktemp -d) &&
  cd "$work" &&
  curl -qfsSLO --proto '=https' --proto-redir '=https' https://aliaydemir.com/nfa-docker-update.sh &&
  curl -qfsSLO --proto '=https' --proto-redir '=https' https://aliaydemir.com/nfa-docker-update.sh.sha256 &&
  sha256sum nfa-docker-update.sh > local.sha256 &&
  cmp local.sha256 nfa-docker-update.sh.sha256 &&
  sudo bash nfa-docker-update.sh
)
```

**Offline update.** Transfer the
[script](https://aliaydemir.com/nfa-docker-update.sh), its
[checksum](https://aliaydemir.com/nfa-docker-update.sh.sha256) and both
[image files for the Docker host](#download-the-image) to a private
directory on the host. Keep the published filenames and run the following
in that directory. For arm64, replace `amd64` with `arm64`.

```bash
sha256sum nfa-docker-update.sh > local.sha256 &&
cmp local.sha256 nfa-docker-update.sh.sha256 &&
sudo bash nfa-docker-update.sh --archive "$PWD/nfa-amd64.tar.gz"
```

The updater expects `nfa-amd64.tar.gz.sha256` beside `nfa-amd64.tar.gz`,
with one lowercase SHA-256 digest, two spaces and the exact archive
filename. Online, it downloads the matching image and checksum itself.
Checksums from the same site detect incomplete or corrupted downloads.
Only run a script and image from a source you trust.

**What changes during the update**

- The updater stops the old container and verifies a private backup under
  `/var/backups` before replacement. The backup includes a tar archive per
  data path, `paths.json` mapping archives to paths, `volumes.json` with
  the new mount plan, `inspect.json` and `SHA256SUMS`. Use
  `--backup-dir /absolute/private/path` to choose another location. Docker
  installed as a snap package sees home folders only: there the backup goes
  to `/root/nfa-backups`, and up to 0.1.82 the updater needs
  `--backup-dir /root/nfa-backups`.
  Protect the backup as it can contain keys and passwords.
- The new container keeps the name, network mode, fixed port mappings,
  environment overrides, log settings and restart policy. The updater reuses
  existing named volumes and copies data from the container into any missing
  ones. The resulting 21 volumes include the 19 in the third example plus
  `/home/nfa/.nfa-state` and `/var/lib/nfa/triggers`. If `nfa` cannot
  write to an existing Setup state volume or its job locks, the updater
  repairs ownership on a new copy and leaves the original volume intact.
  It refuses to proceed if another running container uses these volumes.
- The updater waits up to 120 seconds for the replacement to become healthy.
  Change `--timeout 120` to adjust the wait in seconds. Reserve `--yes`
  for unattended runs after reviewing the plan. On success the old
  container stays stopped under
  `<name>-pre-update-<id>` with automatic restart disabled. Sign in again
  and check your inventory, SSH keys and results.
- If replacement fails, the updater attempts to restart the original
  container under its original name. **Rollback restores the container
  only.** A new release may have changed data on shared volumes. Keep the
  backup for recovery and never start both containers on the same volumes.
- An update that ends before the old container was stopped changes nothing.
  The updater removes the container, the volumes and the backup files it had
  created for the attempt.

**Removing what updates leave behind**

Every update keeps the previous container, its image tag and the backup. Do
not use [Removing NFA completely](#removing-nfa-completely) to clean them up:
that script also deletes the running container and every volume. After final
acceptance, look at what is there. Replace `nfa` in the commands below when
the container has another name:

```bash
sudo docker ps -a --filter 'name=^/?nfa-pre-update-' \
  --format '{{.Names}}: {{.Status}}'
sudo docker image ls nfa
sudo ls -d /var/backups/nfa-update-*
```

Remove the previous containers. `docker rm` without `-f` refuses one that was
started again, and it keeps the named volumes, which the running container
uses as well:

```bash
sudo docker ps -a --filter 'name=^/?nfa-pre-update-' --format '{{.Names}}' |
  while IFS= read -r name; do sudo docker rm "$name"; done
```

Then remove the image tags of earlier releases with
`sudo docker image rm nfa:<version>`; Docker refuses one that a container
still uses. Delete an old backup directory by hand, it contains keys and
passwords.

An update that failed after the old container was stopped leaves
`nfa-failed-<id>` or `nfa-candidate-<id>`, with the volumes created for that
attempt. With the original container running again, remove both:

```bash
failed=nfa-failed-20260708-120000-1a2b3c4d    # the exact name on this host
sudo docker rm "$failed" &&
  sudo docker volume ls -q \
    --filter "label=io.nfa.host-update.id=${failed#nfa-*-}" |
  while IFS= read -r volume; do sudo docker volume rm "$volume"; done
```

### From inside the container

**Setup → Update NFA** works in a container whose image has the update
program (`sudo docker exec nfa test -f /usr/local/libexec/nfa-inplace-update.py`)
and whose settings are on a volume (`/home/nfa/nfa/config`, as in the second
and third of the [three examples](#three-examples) and in the Compose files).
The step says so when one of the two is missing. It also refuses a container
in which the web root (`/var/www/html`) or `/home/nfa/nfa` is a volume or a
bind mount as a whole: a release put in there would replace what that volume
holds. Volumes on directories inside them, as this guide has them, are fine.

**Update NFA** downloads <https://aliaydemir.com/nfa-src.tar.gz>, the source
of the latest image build, into the container; where a checksum is published
beside the archive it is checked. Where the container does not reach that
site, download the archive on another machine, or package a reviewed checkout
with `git archive --format=tar.gz --prefix=nfa-src/ -o nfa-src.tar.gz HEAD`,
and upload it under **Offline update** on the same page.

What happens:

1. The release is checked and its files are laid out beside the running
   ones, by the steps the Dockerfile uses for them. Nothing of the running
   NFA changes yet; a release that is refused leaves no trace.
2. The container is started again. A running deploy, diff, generate, device
   provisioning or OS upgrade job is given up to ten minutes to finish first.
   If it takes longer, the container keeps running and the page says that the
   release is prepared: run `sudo docker restart nfa` on the host when the
   job has finished.
   The container comes back by a restart policy of
   `unless-stopped` (`--restart unless-stopped` in this guide, the Compose
   files) or `always`. With `on-failure` or without a policy it stays down,
   because it ends without an error: start it with `sudo docker start nfa`.
3. Before any service runs, the files are put in place: the web root and
   `/home/nfa/nfa` as a whole, NFA's commands and root-owned programs, the
   nginx site and the start script. What is mounted and the data directories
   (`monitor-results`, `lldp-results`, `alert-states`, `config`,
   `system-config`, `configs`, `hstr`, `generated_config_folder`,
   `provision-uploads`) are not touched, nor is anything outside those paths:
   `/etc`, SSH keys, sessions, the Ansible directory, NetAgent.
   The updater checks the mount table again on startup. A volume covering
   `/usr/local/bin`, `/usr/local/libexec`, `/etc/nginx/sites-available`
   or a parent of these directories requires an update on the host. A
   missing or unreadable mount table stops file replacement. A restart
   after an interruption verifies both the release and its rollback copy
   before continuing. If the rollback copy is incomplete, service startup
   stays blocked until recovery succeeds or you recreate the container
   from its image with the same data volumes.
4. The start script of the release runs, as it would in a container of the
   new image. Once its web server answers (the request of the image's health
   check, asked every two seconds) the update is kept and the page shows the
   result.
5. A release that does not get that far is taken out again by the start
   after it: the files it replaced are put back, and the page says so. That
   includes a release whose nginx cannot take its port. Should putting the
   files back fail as well (a full disk, for one), their copy is kept and
   every later start tries again. Until one succeeds nothing of NFA starts and
   no page answers: `sudo docker logs nfa` has the reason.

What to know before using it:

- **The image is not changed.** `sudo docker exec nfa cat /var/www/html/VERSION`
  prints the version that runs,
  `sudo docker exec nfa cat /usr/local/share/nfa/image-version` the one of the
  image. A container that is created again (`docker compose up` after a
  change, `docker rm` and `docker run`, the scripts below) runs the NFA of
  its image again. NFA notices that: the start log and Setup say that the
  data was last used by a newer NFA. Update again from Setup, or load the
  newer image. Creating the container again is also the way back from an
  update made here.
- **A release that needs a new image is refused.** A release whose NFA does
  not run on the packages and the base of an older image carries a higher
  `docker/IMAGE_LEVEL`; so is one whose start script begins differently. The
  page then names this section: update on the host.
- **The container restarts.** A collection that is running is interrupted;
  the next one replaces it. The update waits for device jobs only as long as
  step 2 says, so let provisioning and OS upgrades finish first, as before an
  update on the host.
- **Starting a release may change data.** As with a new image, the start
  script of the release may migrate what is on the volumes. Taking the
  release out again does not undo that; for a way back that includes the
  data, use the [Docker host updater](#docker-host-updater) or the
  [migration script](#legacy-or-direct-docker-run-migration), which keep a
  backup. The Compose script below keeps the previous image only.
- **A container without volumes** keeps its settings inside itself, and
  putting a release in would set them back to those of the image. The step
  refuses. Use the [Docker host updater](#docker-host-updater) or the
  [Legacy or direct `docker run` migration](#legacy-or-direct-docker-run-migration).

### On the host

> The public export endpoints (`/export_json`, `/<domain>/export_json|csv`,
> `/lldp_results/export_json|csv`, `/ai/export_json` — see
> [README machine-readable exports](README.md#02j-machine-readable-exports-public-api))
> ship inside the image (html CGIs + nginx site + nfa modules are COPY'd at
> build time), so picking them up requires an update of the image or of the
> container's files, as described above — there is no html bind mount to
> hot-patch.

> **Cumulus switch with host networking:** an image whose start-up log says
> `outbound via mgmt` adds a routing rule to the switch at every start, and
> the switch then stops answering ARP and ping on its in-band IPv4 addresses
> and loses its BGP sessions with numbered IPv4 neighbors. A rollback to such
> an image, automatic or by hand, brings the rule back; so does starting a
> retained pre-upgrade container. If that happened, stop the container and
> clear the rule as described under [Management VRF](#management-vrf). The
> two update scripts below print a `WARNING:` line when they find the rule on
> the host after a rollback. A failed `docker run` migration starts the
> previous container again only if it was running when the script stopped
> it; a container that was stopped beforehand stays stopped.
>
> Take the update steps from this revision of the guide: they enter the
> management VRF explicitly with `nfa-vrf`. Earlier revisions test readiness
> with a plain `curl` started through `docker exec`, which starts outside the
> VRF. That probe still succeeds against the current image, because the
> image's own `curl` moves itself in. A probe that bypasses it, such as
> `/usr/bin/curl` or another HTTP client, cannot reach a web service that
> runs inside the VRF: an update script that uses one would report a healthy
> replacement as failed and roll back to the old image.

Loading a new archive does not update a running container: `docker load`
only moves the `nfa:latest` tag, and `sudo docker restart nfa` starts the
image the container was created from. The container has to be created again,
as the steps below do. Afterwards
`sudo docker exec nfa cat /var/www/html/VERSION` prints the new version.
NFA starts at 0.1.0. For existing LLDPq deployments, the
[LLDPq 4.2.x](CHANGELOG.md#lldpq-42x-upgrade-notes) and
[LLDPq 4.3.1](CHANGELOG.md#lldpq-431-upgrade-notes) notes explain changes
to previously saved configuration and monitoring history.

### Cumulus switch with host networking

The container has to be created with host networking again, and the current
image does not start without `CONSOLE_PTY_PORT` on a switch whose NVUE API
holds loopback TCP/8765 (see [Quick start](#on-a-cumulus-switch)). A container
from LLDPq before 4.0.0 could run without that setting. Set it explicitly
on the new NFA deployment.

The evaluation container, the first example in Quick start, keeps nothing
outside itself.
Replacing it discards its configuration, SSH keys and results:

```bash
sudo docker load < nfa-amd64.tar.gz &&
  sudo docker rm -f nfa &&
  sudo docker run -d --name nfa \
    --privileged \
    --restart unless-stopped \
    --network host \
    -e CONSOLE_PTY_PORT=18765 \
    -e NFA_DHCP_MODE=disabled \
    -e DHCP_AUTOSTART=false \
    nfa:latest
```

Then check the start, the version, and that the routing rule of the older
images is gone:

```bash
sleep 30
sudo docker logs nfa 2>&1 | grep -E 'VRF|ready|ERROR'
sudo docker exec nfa cat /var/www/html/VERSION
ip -4 rule show | grep '^100:'    # prints nothing
```

A `docker run` container that has to keep its data is updated with the
[Docker host updater](#docker-host-updater), which keeps host networking and
`CONSOLE_PTY_PORT`; where the switch has no Python 3.8, and for Compose, with
one of the two scripts below. For a Compose deployment, first make sure the
service's `environment:` sets `CONSOLE_PTY_PORT`, as shown under
[Host-network monitoring](#host-network-monitoring-with-host-managed-config-advanced).
For a `docker run` container, put `--network host` and
`-e CONSOLE_PTY_PORT=18765` in the migration script's `extra_args` in place
of its `-p` line; the script stops before changing anything when the old
container used host networking and `extra_args` does not.

### Compose deployments

For a **Compose deployment**, update from the same checkout directory, with
the same Compose file, environment, and optional `-p` project name used to
create it. The example below is monitoring mode; substitute
`docker/docker-compose.provisioning.yml` and export its required interface/IP
values for provisioning mode. If the deployment used `-p`, export that exact
name as `NFA_COMPOSE_PROJECT_NAME` first. The manifest check below prevents
loading an archive with the wrong tag. Download or build the new archive and
verify it as described in [Quick start](#quick-start).

Save the block as a file in the checkout directory, for example
`nfa-update.sh`, and run it with `bash ./nfa-update.sh`. Do not paste it
into a login shell: `set -Eeuo pipefail` and `exit` would act on that shell
and close the session at the first failing command.

```bash
set -Eeuo pipefail
compose_file=docker/docker-compose.yml
image_archive=$HOME/nfa-amd64.tar.gz   # use nfa-arm64.tar.gz on ARM64
stamp=$(date +%Y%m%d-%H%M%S)
rollback_image="nfa:pre-upgrade-$stamp"
compose_env=(sudo env "TZ=${TZ:-UTC}")
if [[ $compose_file == *provisioning* ]]; then
  : "${DHCP_INTERFACE:?Export the original DHCP_INTERFACE}"
  : "${PROVISION_SERVER_IP:?Export the original PROVISION_SERVER_IP}"
  compose_env+=(
    "DHCP_INTERFACE=$DHCP_INTERFACE"
    "PROVISION_SERVER_IP=$PROVISION_SERVER_IP"
  )
else
  NFA_PORT=${NFA_PORT:-127.0.0.1:8080}
  compose_env+=("NFA_PORT=$NFA_PORT")
fi
compose=("${compose_env[@]}" docker compose -f "$compose_file")
if [[ -n ${NFA_COMPOSE_PROJECT_NAME:-} ]]; then
  compose+=(-p "$NFA_COMPOSE_PROJECT_NAME")
fi

# Two minutes: a new container first copies the reports of the last scan, which
# are gigabytes with some hundred switches.
wait_ready() {
  for _ in {1..120}; do
    # The web service may be listening inside the management VRF; nfa-vrf
    # starts the probe there. LLDPq images before 4.2.5 kept their services
    # outside the VRF.
    if sudo docker exec nfa sh -c '
         if command -v nfa-vrf >/dev/null 2>&1; then
           exec nfa-vrf curl -fsS "http://127.0.0.1:${NFA_HTTP_PORT:-80}/login.html"
         fi
         exec curl -fsS "http://127.0.0.1:${NFA_HTTP_PORT:-80}/login.html"' >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  return 1
}

# A rollback can restore an image that adds the management-VRF routing rule
# to a Cumulus switch at every start (see "Management VRF" in this guide).
warn_mgmt_rule() {
  local table
  if table=$(ip vrf show mgmt 2>/dev/null | awk '$1 == "mgmt" {print $2}') &&
     [[ -n $table ]] &&
     ip -4 rule show 2>/dev/null |
       grep -E "^100:[[:space:]]+from all lookup (mgmt|$table)[[:space:]]*\$" \
         >/dev/null; then
    echo "WARNING: the routing rule '100: from all lookup mgmt' is on this host. Affected LLDPq images through 4.2.4 add it at every start: see Management VRF in DOCKER.md before leaving the restored container running." >&2
  fi
}

"${compose[@]}" config >/dev/null
test -s "$image_archive"
archive_manifest=$(tar -xOzf "$image_archive" manifest.json)
[[ $archive_manifest == *'"nfa:latest"'* ]]
old_image_id=$(sudo docker inspect --format '{{.Image}}' nfa)
sudo docker image tag "$old_image_id" "$rollback_image"
sudo docker load < "$image_archive"
new_image_id=$(sudo docker image inspect --format '{{.Id}}' nfa:latest)
if [[ $new_image_id == "$old_image_id" ]]; then
  sudo docker image rm "$rollback_image" >/dev/null || true
  echo "The archive holds the image that nfa already runs; nothing was replaced." >&2
  exit 1
fi
if ! "${compose[@]}" up -d --no-build --force-recreate || \
   ! wait_ready; then
  "${compose[@]}" logs --tail 100 nfa || true
  sudo docker image tag "$rollback_image" nfa:latest
  "${compose[@]}" up -d --no-build --force-recreate ||
    echo "Recreating the service from the previous image failed." >&2
  wait_ready ||
    echo "The previous image is not ready either." >&2
  echo "Replacement failed; the previous image was restored." >&2
  warn_mgmt_rule
  exit 1
fi
echo "Readiness verified; rollback image retained as $rollback_image"
```

Named volumes and Compose labels remain attached; a failed readiness check
attempts to restore the previous **image**. This is not a persistent-state
rollback: startup may migrate or otherwise update shared named volumes, and
those changes are not reversed. Take a consistent external snapshot first if
the deployment requires data rollback as well.

For an image rollback after readiness was verified, the variables and
functions of the script are gone with it. Copy the saved file, keep its lines
up to and including the `warn_mgmt_rule` function (they rebuild the same
`compose` array and environment), and replace the rest with the lines below,
with `rollback_image` set to the exact tag the update printed. Run the copy
with `bash` in the same way, with the same exported variables:

```bash
rollback_image='nfa:pre-upgrade-<timestamp>'
sudo docker image tag "$rollback_image" nfa:latest
"${compose[@]}" up -d --no-build --force-recreate
wait_ready || echo "The restored image is not ready." >&2
warn_mgmt_rule
```

After final acceptance, remove that tag with
`sudo docker image rm nfa:pre-upgrade-<timestamp>`.

### Legacy or direct `docker run` migration

The longer migration below is only for a legacy or direct `docker run`
container. It captures the complete old `docker inspect` configuration, stops
the container before copying mutable state, migrates into fresh per-attempt
named volumes, and keeps the stopped old container under a rollback name, also
after readiness passed. Its writable layer and original volumes are retained; only
mounts deliberately reused through `extra_args` remain shared.

> Before starting, let active Assets/LLDP refreshes,
> discovery/post-provision jobs, and OS upgrades reach a terminal state. Do
> not change Setup or Provision configuration while the backup is being
> captured. If any job state is ambiguous, leave
> `NFA_MIGRATION_OPTIONS_CONFIRMED` unset and inspect the old container; the
> script will only inspect the deployment and prepare backup metadata; it will
> not load the candidate image or stop/replace the running container.

Save the block as a file next to the image archive, for example
`nfa-migrate.sh`, edit `extra_args` in that file, and run it with
`bash ./nfa-migrate.sh`. Do not paste it into a login shell: its `set` and
`exit` lines, the first pass's `exit 2` among them, would close the session.

```bash
# One-time migration backup + image/container rollback replacement
set -Eeuo pipefail
umask 077
container=nfa
stamp=$(date +%Y%m%d-%H%M%S)
old_container="${container}-pre-upgrade-${stamp}"
backup="$HOME/nfa-container-backup-$stamp"
volume_prefix="${container}-migration-${stamp}"
image_archive=nfa-amd64.tar.gz             # use nfa-arm64.tar.gz on ARM64
mkdir -p "$backup/app-config" "$backup/ssh" "$backup/ansible" \
  "$backup/web-root" "$backup/netagent" "$backup/dhcp-state" "$backup/lldp-jobs" \
  "$backup/assets-jobs" "$backup/upgrade-jobs" "$backup/ai" \
  "$backup/provision-jobs" "$backup/provision-state"
sudo docker container inspect "$container" >/dev/null
old_image_id=$(sudo docker inspect --format '{{.Image}}' "$container")
rollback_image="nfa:pre-migration-$stamp"
sudo docker inspect "$container" > "$backup/container-inspect.json"
sudo docker inspect --format \
  'Restart={{json .HostConfig.RestartPolicy}} Env={{json .Config.Env}} Mounts={{json .Mounts}} Network={{json .HostConfig.NetworkMode}} Ports={{json .HostConfig.PortBindings}}' \
  "$container" > "$backup/container-options.txt"

# Validate the candidate archive and its expected tag before requesting the
# outage. This prevents an unrelated archive from silently reusing the old
# nfa:latest tag.
test -s "$image_archive"
archive_manifest=$(tar -xOzf "$image_archive" manifest.json)
[[ $archive_manifest == *'"nfa:latest"'* ]]

copy_required() {
  src=$1 dest=$2
  # -L follows application symlinks such as /etc/nfa.conf.
  sudo docker cp -L "$container:$src" "$dest"
  test -e "$dest"
}
copy_tree_required() {
  src=$1 dest=$2
  sudo docker cp "$container:$src" "$dest"
}
copy_optional() {
  src=$1 dest=$2
  error_file=$(mktemp)
  if sudo docker cp -L "$container:$src" "$dest" 2>"$error_file"; then
    rm -f "$error_file"
    test -e "$dest"
    return
  fi
  # docker cp works for both running and stopped containers. Only a confirmed
  # missing optional path may be skipped; daemon/storage/permission failures
  # abort the migration; the error trap restarts the previous container.
  if grep -Eqi 'no such file or directory|could not find the file' "$error_file"; then
    rm -f "$error_file"
    return 0
  fi
  cat "$error_file" >&2
  rm -f "$error_file"
  return 1
}
copy_tree_optional() {
  src=$1 dest=$2
  error_file=$(mktemp)
  if sudo docker cp "$container:$src" "$dest" 2>"$error_file"; then
    rm -f "$error_file"
    return
  fi
  if grep -Eqi 'no such file or directory|could not find the file' "$error_file"; then
    rm -f "$error_file"
    return 0
  fi
  cat "$error_file" >&2
  rm -f "$error_file"
  return 1
}
# A rollback can restore an image that adds the management-VRF routing rule
# to a Cumulus switch at every start (see "Management VRF" in this guide).
warn_mgmt_rule() {
  local table
  if table=$(ip vrf show mgmt 2>/dev/null | awk '$1 == "mgmt" {print $2}') &&
     [[ -n $table ]] &&
     ip -4 rule show 2>/dev/null |
       grep -E "^100:[[:space:]]+from all lookup (mgmt|$table)[[:space:]]*\$" \
         >/dev/null; then
    echo "WARNING: the routing rule '100: from all lookup mgmt' is on this host. Affected LLDPq images through 4.2.4 add it at every start: see Management VRF in DOCKER.md before leaving the restored container running." >&2
  fi
}

# Review the captured options before allowing the short outage. Add every
# deployment-specific -e/-v/-p/--network/--restart option to extra_args below.
# If Ansible was a host bind mount, remove the Ansible named-volume entry
# from persistent_args and put that bind mount in extra_args instead.
# The defaults below are intentionally bridge-mode monitoring. On a Cumulus
# switch replace the -p line with --network host and -e CONSOLE_PTY_PORT=18765.
cat "$backup/container-options.txt"
extra_args=(
  --privileged
  --restart unless-stopped
  -p 0.0.0.0:8080:80
  -e NFA_DHCP_MODE=disabled
  -e DHCP_AUTOSTART=false
)
persistent_args=(
  -v "${volume_prefix}-data:/home/nfa/nfa/monitor-results"
  -v "${volume_prefix}-lldp-data:/home/nfa/nfa/lldp-results"
  -v "${volume_prefix}-alert-state:/home/nfa/nfa/alert-states"
  -v "${volume_prefix}-lldp-jobs:/var/lib/nfa/lldp-jobs"
  -v "${volume_prefix}-assets-jobs:/var/lib/nfa/assets-jobs"
  -v "${volume_prefix}-upgrade-jobs:/var/lib/nfa/upgrade-jobs"
  -v "${volume_prefix}-ai-state:/var/lib/nfa/ai"
  -v "${volume_prefix}-provision-jobs:/var/lib/nfa/provision-jobs"
  -v "${volume_prefix}-provision-state:/var/lib/nfa/provision-state"
  -v "${volume_prefix}-dhcp-state:/var/lib/dhcp"
  -v "${volume_prefix}-configs:/var/www/html/configs"
  -v "${volume_prefix}-hstr:/var/www/html/hstr"
  -v "${volume_prefix}-generated-configs:/var/www/html/generated_config_folder"
  -v "${volume_prefix}-provision-files:/var/www/html/provision-uploads"
  -v "${volume_prefix}-system-config:/home/nfa/nfa/system-config"
  -v "${volume_prefix}-app-config:/home/nfa/nfa/config"
  -v "${volume_prefix}-ssh:/home/nfa/.ssh"
  -v "${volume_prefix}-ansible:/home/nfa/ansible"
  -v "${volume_prefix}-netagent:/home/nfa/netagent"
)
migration_volumes=()
for ((i=0; i<${#persistent_args[@]}; i+=2)); do
  volume_spec=${persistent_args[i+1]}
  migration_volumes+=("${volume_spec%%:*}")
done
# A container that shares the host network of a Cumulus switch (a host with a
# VRF named mgmt) needs host networking again: from a bridge network the new
# image can neither remove the routing rule an older image left on the switch
# nor serve the web UI on the switch's management address.
old_network=$(sudo docker inspect --format '{{.HostConfig.NetworkMode}}' "$container")
extra_args_text=" ${extra_args[*]} "
if [[ $old_network == host ]] &&
   [[ $(ip vrf show mgmt 2>/dev/null) == "mgmt "* ]] &&
   [[ $extra_args_text != *" --network host "* &&
      $extra_args_text != *" --network=host "* &&
      $extra_args_text != *" --net host "* &&
      $extra_args_text != *" --net=host "* ]]; then
  echo "Running container unchanged. It uses host networking on a host with a mgmt VRF (a Cumulus switch), and extra_args does not: replace the -p line in extra_args with --network host and -e CONSOLE_PTY_PORT=18765, then rerun." >&2
  exit 2
fi
if [[ ${NFA_MIGRATION_OPTIONS_CONFIRMED:-false} != true ]]; then
  echo "Running container unchanged. Review $backup/container-options.txt, edit extra_args/persistent_args, export NFA_MIGRATION_OPTIONS_CONFIRMED=true, then rerun." >&2
  exit 2
fi

sudo docker image tag "$old_image_id" "$rollback_image"
if ! sudo docker load < "$image_archive" || \
   ! sudo docker image inspect nfa:latest >/dev/null; then
  sudo docker image tag "$rollback_image" nfa:latest
  exit 1
fi
new_image_id=$(sudo docker image inspect --format '{{.Id}}' nfa:latest)
if [[ $new_image_id == "$old_image_id" ]]; then
  echo "WARNING: the archive holds the image that $container already runs; the migration continues with that same image." >&2
fi

rollback_container() {
  rc=$?
  trap - ERR INT TERM
  set +e
  if [[ ${old_rename_intent:-false} == true ]] && \
     sudo docker container inspect "$old_container" >/dev/null 2>&1; then
    sudo docker rm -f "$container" >/dev/null 2>&1
    sudo docker rename "$old_container" "$container"
    if [[ $was_running == true ]]; then
      sudo docker start "$container"
      echo "Replacement failed; the previous container was restarted (deliberately reused mounts were not rolled back)." >&2
    else
      echo "Replacement failed; the previous container was left stopped, as it was before the migration (deliberately reused mounts were not rolled back)." >&2
    fi
  else
    # Failure before/while rename: the live container still has its original
    # name and may only need to be started again.
    if [[ $was_running == true ]]; then
      sudo docker start "$container" >/dev/null 2>&1 || true
      echo "Replacement failed before the rollback rename completed; the original container was left in place." >&2
    else
      echo "Replacement failed before the rollback rename completed; the original container was left in place and stopped, as it was before the migration." >&2
    fi
  fi
  sudo docker volume rm "${migration_volumes[@]}" >/dev/null 2>&1 || true
  sudo docker image tag "$rollback_image" nfa:latest >/dev/null 2>&1 || true
  # An affected image adds the rule within its first seconds.
  sleep 3
  warn_mgmt_rule
  exit "$rc"
}

# Keep the old container intact under a rollback name.
if sudo docker container inspect "$old_container" >/dev/null 2>&1; then
  echo "Rollback name already exists: $old_container" >&2
  exit 1
fi
old_rename_intent=false
# A container that was already stopped is not started again by a rollback: an
# affected LLDPq image through 4.2.4 would add the routing rule back to a Cumulus switch.
was_running=$(sudo docker inspect -f '{{.State.Running}}' "$container")
trap rollback_container ERR INT TERM
sudo docker stop "$container"

# Copy all mutable state only after the legacy container is stopped. Core
# identity is required; every other existing path must copy successfully.
copy_required /etc/nfa.conf "$backup/nfa.conf"
copy_optional /etc/dhcp/dhcpd.conf "$backup/dhcpd.conf"
copy_optional /etc/dhcp/dhcpd.hosts "$backup/dhcpd.hosts"
copy_optional /etc/default/isc-dhcp-server "$backup/isc-dhcp-server"
copy_optional /home/nfa/nfa/monitor-results "$backup/monitor-results"
copy_optional /home/nfa/nfa/lldp-results "$backup/lldp-results"
copy_optional /home/nfa/nfa/alert-states "$backup/alert-states"
copy_tree_optional /var/lib/nfa/lldp-jobs/. "$backup/lldp-jobs/"
copy_tree_optional /var/lib/nfa/assets-jobs/. "$backup/assets-jobs/"
copy_tree_optional /var/lib/nfa/upgrade-jobs/. "$backup/upgrade-jobs/"
copy_tree_optional /var/lib/nfa/ai/. "$backup/ai/"
copy_tree_optional /var/lib/nfa/provision-jobs/. "$backup/provision-jobs/"
copy_tree_optional /var/lib/nfa/provision-state/. "$backup/provision-state/"
copy_optional /var/www/html/configs "$backup/configs"
copy_optional /var/www/html/hstr "$backup/hstr"
copy_tree_optional /home/nfa/.ssh/. "$backup/ssh/"
copy_tree_optional /home/nfa/ansible/. "$backup/ansible/"
copy_tree_optional /home/nfa/netagent/. "$backup/netagent/"
copy_tree_optional /var/lib/dhcp/. "$backup/dhcp-state/"
# Preserve root-level uploaded images/ONIE aliases and every other dynamic web
# artifact. Static application files are retained in the backup but are not
# copied over the replacement image.
copy_tree_required /var/www/html/. "$backup/web-root/"
copy_optional /home/nfa/nfa/devices.yaml "$backup/app-config/devices.yaml"
copy_optional /home/nfa/nfa/tracking.yaml "$backup/app-config/tracking.yaml"
copy_optional /home/nfa/nfa/bmc.yaml "$backup/app-config/bmc.yaml"
copy_optional /home/nfa/nfa/notifications.yaml "$backup/app-config/notifications.yaml"
copy_optional /var/www/html/inventory.json "$backup/app-config/inventory.json"
copy_optional /var/www/html/topology.dot "$backup/app-config/topology.dot"
copy_optional /var/www/html/topology_config.yaml "$backup/app-config/topology_config.yaml"
copy_optional /etc/nfa-users.conf "$backup/app-config/nfa-users.conf"
copy_optional /var/www/html/cumulus-ztp.sh "$backup/app-config/cumulus-ztp.sh"
copy_optional /var/www/html/serial-mapping.txt "$backup/app-config/serial-mapping.txt"
copy_optional /var/www/html/display-aliases.json "$backup/app-config/display-aliases.json"
test -s "$backup/nfa.conf"
printf 'backup completed for %s at %s\n' "$container" "$(date -Is)" > "$backup/COMPLETE"
test -s "$backup/COMPLETE"

old_rename_intent=true
sudo docker rename "$container" "$old_container"
sudo docker create --name "$container" \
  "${extra_args[@]}" "${persistent_args[@]}" \
  nfa:latest

# Import the legacy data into the new named volumes while the container is stopped.
sudo docker cp "$backup/nfa.conf" "$container":/home/nfa/nfa/system-config/nfa.conf
test ! -f "$backup/dhcpd.conf" || sudo docker cp "$backup/dhcpd.conf" "$container":/home/nfa/nfa/system-config/dhcpd.conf
test ! -f "$backup/dhcpd.hosts" || sudo docker cp "$backup/dhcpd.hosts" "$container":/home/nfa/nfa/system-config/dhcpd.hosts
test ! -f "$backup/isc-dhcp-server" || sudo docker cp "$backup/isc-dhcp-server" "$container":/home/nfa/nfa/system-config/isc-dhcp-server
test ! -d "$backup/monitor-results" || sudo docker cp "$backup/monitor-results/." "$container":/home/nfa/nfa/monitor-results/
test ! -d "$backup/lldp-results" || sudo docker cp "$backup/lldp-results/." "$container":/home/nfa/nfa/lldp-results/
test ! -d "$backup/alert-states" || sudo docker cp "$backup/alert-states/." "$container":/home/nfa/nfa/alert-states/
sudo docker cp "$backup/lldp-jobs/." "$container":/var/lib/nfa/lldp-jobs/
sudo docker cp "$backup/assets-jobs/." "$container":/var/lib/nfa/assets-jobs/
sudo docker cp "$backup/upgrade-jobs/." "$container":/var/lib/nfa/upgrade-jobs/
sudo docker cp "$backup/ai/." "$container":/var/lib/nfa/ai/
sudo docker cp "$backup/provision-jobs/." "$container":/var/lib/nfa/provision-jobs/
sudo docker cp "$backup/provision-state/." "$container":/var/lib/nfa/provision-state/
test ! -d "$backup/configs" || sudo docker cp "$backup/configs/." "$container":/var/www/html/configs/
test ! -d "$backup/hstr" || sudo docker cp "$backup/hstr/." "$container":/var/www/html/hstr/
sudo docker cp "$backup/app-config/." "$container":/home/nfa/nfa/config/
sudo docker cp "$backup/ssh/." "$container":/home/nfa/.ssh/
sudo docker cp "$backup/ansible/." "$container":/home/nfa/ansible/
sudo docker cp "$backup/netagent/." "$container":/home/nfa/netagent/
sudo docker cp "$backup/dhcp-state/." "$container":/var/lib/dhcp/
test ! -d "$backup/web-root/generated_config_folder" || sudo docker cp "$backup/web-root/generated_config_folder/." "$container":/var/www/html/generated_config_folder/
test ! -d "$backup/web-root/provision-uploads" || sudo docker cp "$backup/web-root/provision-uploads/." "$container":/var/www/html/provision-uploads/

# Legacy images lived directly in WEB_ROOT. Store them in the new provision volume.
shopt -s nullglob
for image in "$backup/web-root"/*.bin "$backup/web-root"/*.img "$backup/web-root"/*.iso; do
  [[ -L "$image" ]] && continue
  sudo docker cp "$image" "$container":/var/www/html/provision-uploads/
done
for alias in onie-installer-x86_64 onie-installer-x86_64-mlnx onie-installer; do
  if [[ -L "$backup/web-root/$alias" ]]; then
    target=$(basename "$(readlink "$backup/web-root/$alias")")
    alias_stage=$(mktemp -d)
    ln -s "$target" "$alias_stage/$alias"
    sudo docker cp "$alias_stage/$alias" "$container":/var/www/html/provision-uploads/
    rm -rf "$alias_stage"
  elif [[ -f "$backup/web-root/$alias" ]]; then
    sudo docker cp "$backup/web-root/$alias" "$container":/var/www/html/provision-uploads/
  fi
done
shopt -u nullglob

# docker cp makes root the owner. The start-up gives NFA's own files back to
# nfa, and starts NetAgent, which runs as nfa as well and needs its own by then.
sudo docker run --rm --entrypoint chown \
  -v "${volume_prefix}-netagent:/home/nfa/netagent" \
  nfa:latest -R nfa:nfa /home/nfa/netagent
sudo docker start "$container"
# Two minutes: a new container first copies the reports of the last scan, which
# are gigabytes with some hundred switches.
ready=false
for _ in {1..120}; do
  if [[ $(sudo docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null) == true ]] && \
     sudo docker exec "$container" sh -c '
       if command -v nfa-vrf >/dev/null 2>&1; then
         exec nfa-vrf curl -fsS "http://127.0.0.1:${NFA_HTTP_PORT:-80}/login.html"
       fi
       exec curl -fsS "http://127.0.0.1:${NFA_HTTP_PORT:-80}/login.html"' >/dev/null 2>&1; then
    ready=true
    break
  fi
  sleep 1
done
if [[ $ready != true ]]; then
  sudo docker logs --tail 100 "$container" >&2 || true
  false
fi

trap - ERR INT TERM
# One that was created with the policy "always" would start again with the host.
sudo docker update --restart=no "$old_container" >/dev/null || true
echo "Upgrade verified. Rollback container retained as: $old_container"
echo "Rollback image retained as: $rollback_image"
echo "For a later rollback, or the clean-up after final acceptance, use the steps that follow this script in the guide with: container=$container stamp=$stamp"
```



If you need an image/container rollback after the readiness check, the old
container and old image are retained. The migration uses per-attempt named
volumes, so its copied state is not shared with the old container; only bind
mounts deliberately preserved through `extra_args` remain shared. The script
has ended and its variables with it: put the `stamp` it printed into the
second line and run:

```bash
container=nfa
stamp=20260708-120000        # the stamp the migration printed
old_container="${container}-pre-upgrade-${stamp}"
rollback_image="nfa:pre-migration-$stamp"
failed_container="${container}-failed-${stamp}"
# Each step runs only if the one before it succeeded: a stamp that names no
# retained container or image leaves the running container untouched.
sudo docker container inspect "$old_container" >/dev/null &&
  sudo docker image tag "$rollback_image" nfa:latest &&
  sudo docker stop "$container" &&
  sudo docker rename "$container" "$failed_container" &&
  sudo docker rename "$old_container" "$container" &&
  sudo docker update --restart=unless-stopped "$container" &&
  sudo docker start "$container"
```

The failed candidate is kept as `nfa-failed-<stamp>` so its per-attempt
volumes remain inspectable and removable. If the block prints
`No such container` or `No such image` instead, the stamp is not the one the
migration printed and nothing was changed.

After final acceptance, remove what the migration retained: the stopped
pre-upgrade container, the volumes only that container uses, and the rollback
image. Do not use [Removing NFA completely](#removing-nfa-completely) for
this; its script also deletes the running container and every volume. First
look at what is about to go:

```bash
container=nfa
stamp=20260708-120000        # the stamp the migration printed
old_container="${container}-pre-upgrade-${stamp}"
# Read the volume names while the container still exists.
old_volumes=$(sudo docker inspect --format \
  '{{range .Mounts}}{{if eq .Type "volume"}}{{println .Name}}{{end}}{{end}}' \
  "$old_container")
sudo docker ps -a --filter "name=$old_container" --format '{{.Names}}: {{.Status}}'
printf '%s\n' "$old_volumes"
```

Then, in the same shell, remove it. `docker rm` without `-f` refuses a
container that was started again, and Docker refuses to delete a volume that
another container still uses, such as one deliberately shared through
`extra_args`; that volume is kept:

```bash
sudo docker rm "$old_container"
while IFS= read -r volume; do
  [ -n "$volume" ] || continue
  sudo docker volume rm "$volume" ||
    echo "kept (still in use): $volume" >&2
done <<< "$old_volumes"
sudo docker image rm "nfa:pre-migration-$stamp"
```

A failed candidate left by a rollback is removed the same way, with
`old_container="${container}-failed-${stamp}"`. The backup directory
`~/nfa-container-backup-<stamp>` holds configuration and SSH keys; review it
and delete it by hand.

A migration that failed and put the previous container back by itself leaves
no extra container or volume, but it keeps its image tag and its backup
directory, one of each per attempt. List the tags and remove the ones of
abandoned attempts; the image itself stays while a container uses it:

```bash
sudo docker image ls --filter 'reference=nfa:pre-migration-*'
stamp=20260708-120000        # the stamp of the abandoned attempt, from the list
sudo docker image rm "nfa:pre-migration-$stamp"
```

## Building and checking an image

Build the archive from the root of a reviewed source checkout on a machine
with Docker and Python 3 installed.

```bash
./docker/docker-build.sh
```

The build leaves two files in the home directory, `~/nfa-<arch>.tar.gz` and
`~/nfa-<arch>.tar.gz.sha256`. The second holds one line, the SHA-256 and the
bare archive name, so `sha256sum -c` works wherever both files are kept
together (see [Quick start](#quick-start)); publish or copy them as a pair.
If neither `sha256sum` nor `shasum` is available, the build prints
`SHA-256 not written`. It can produce a first archive without the checksum.
A failed export or checksum calculation preserves the previous verified pair.
Both `nfa:latest` and the version tag are included in the archive. When releasing,
publish the archive and its checksum before the new `VERSION` file: the web
UI's update notice follows `VERSION`, and an operator who fetches the archive
too early gets the image that is already running.

Builds that publish the same archive coordinate through
`~/.local/state/nfa-build-docker/nfa-<arch>.tar.gz.publish.flock`. Keep this
file in place between builds. The operating system releases the lock when
its holders exit. When switching from a checkout that keeps the lock beside
the archive, let its builds finish and update any automation that locks the
archive to use the new path before starting another build.

A second lock coordinates builders using the same Docker daemon from different
accounts on one machine. It uses a read-only file in `/tmp` named from a hash
of the daemon ID. Leave it in place during builds. Independent clients on
other machines may also move the tags. The script checks both saved tags,
the architecture, the version and the Git revision inside the exported
archive before replacing the previous pair. If that check fails, wait for
other builds to finish and rerun the build.

Before an image is released, check it once on a Cumulus switch. The check
needs the switch's TCP/80 and the console port, so no NFA container may be
running there. Copy the archive and the folder `docker` of the checkout to the
switch, then:

```bash
sudo docker load < nfa-amd64.tar.gz
sudo bash docker/test-mgmt-vrf-switch.sh
```

`IMAGE=<tag>` chooses another image than `nfa:latest`, for example
`sudo IMAGE=nfa:0.1.61 bash docker/test-mgmt-vrf-switch.sh`. The script
starts a temporary container with host networking, checks that the services
run inside the management VRF, compares the host's routing rules, routes and
sysctls before the start, while the container runs and after it is removed,
and removes the container again. It prints one `ok` or `FAIL` line per check
and ends with `<n> checks, <m> failed`: exit status 0 when every check
passed, 1 when one failed, 2 when it could not run on this host (no `mgmt`
VRF, a port in use, the image not loaded).

The update from inside a container is checked on any Docker host, from the
checkout the image was built from:

```bash
sudo bash docker/test-inplace-update.sh nfa:latest
```

The script starts a temporary container with volumes of its own and
publishes nothing on the host. It puts a release made of the checked-out
commit into the container and expects it to come back on that version with
its settings in place, gives it a release that does not start and one whose
nginx cannot take its port and expects the version before to be put back
each time, gives it one that asks for a newer image and expects a refusal,
and creates the container again to see it return to the NFA of its image. It ends with `PASS` or with a `FAIL` line and the logs,
and removes the container and its volumes.

## Streaming telemetry

The optional OTEL Collector, Prometheus, and Alertmanager stack runs as a
separate Compose project on the Docker host. Do not delete or recreate NFA
merely to enable telemetry.

With bridge networking or Docker Desktop, `127.0.0.1` inside NFA is not the
Docker host. Set `PROMETHEUS_URL` to an address reachable from the NFA
container and manage the telemetry stack from the host. Linux host-network
deployments can use `http://127.0.0.1:9090`. Where NFA runs inside the
management VRF (see [Management VRF](#management-vrf)), `127.0.0.1` is that
VRF's loopback: confirm that Prometheus answers there with
`sudo docker exec nfa nfa-vrf curl -s http://127.0.0.1:9090/-/ready`, and
put a management-network address in `PROMETHEUS_URL` if it does not.

The telemetry assets are in the source repository; they are not embedded in
the NFA image. Copy and start the stack without overwriting an
existing deployment. Set `NFA_SOURCE_DIR` first if an existing checkout is
somewhere other than `$HOME/nfa-src`. For production, point it at a reviewed
revision; the fallback clone obtains the current default branch and must be
reviewed before use:

```bash
set -Eeuo pipefail
umask 077
source_dir=${NFA_SOURCE_DIR:-"$HOME/nfa-src"}
telemetry_dir="$HOME/nfa-telemetry"
if [[ ! -f "$source_dir/telemetry/docker-compose.yaml" ]]; then
  if [[ -e "$source_dir" ]]; then
    echo "Source directory exists but has no telemetry stack: $source_dir" >&2
    exit 1
  fi
  git clone --depth 1 https://github.com/aliaydemir/nfa-src.git "$source_dir"
fi
if [[ -e "$telemetry_dir" ]]; then
  echo "Refusing to overwrite existing telemetry directory: $telemetry_dir" >&2
  exit 1
fi
cp -R "$source_dir/telemetry" "$telemetry_dir"
# The three containers read these files as users of their own.
chmod 644 "$telemetry_dir"/config/*.yaml
```

Look through the copied `docker-compose.yaml` before starting it. The repository
defaults publish OTLP/gRPC (4317), for the switches, on every host interface, and
OTLP/HTTP (4318), the collector exporter (8889), Prometheus (9090), and
Alertmanager (9093) on `127.0.0.1` alone. None has application authentication;
Prometheus also enables its lifecycle and admin APIs.

- The three images have fixed versions, the ones the release was tried with.
Replace them with digests where your rules ask for that.
- Remove the host mapping for 8889; Prometheus reaches it on the internal
Compose network.
- Publish only the OTLP receiver actually used, bind it to a specific
management address, and restrict it to the switch source prefixes in the chain
`DOCKER-USER`: `ufw` does not see a published port.
- Remove the Alertmanager host mapping unless administrators need it. Bind any
required UI/API port to loopback or a protected management address.
- Remove Prometheus's `--web.enable-admin-api` unless explicitly required.
Loopback is right for 9090 where NFA uses the network of the host. **An NFA with
bridge networking does not reach it there**: bind 9090 to a protected host address
reachable only by the NFA bridge network and trusted administrators.
- Prometheus keeps 30 days, or up to 30 GB where that is reached first
(`--storage.tsdb.retention.size`).

Do not start the stack until those bindings and firewall rules are in place:

```bash
nano "$HOME/nfa-telemetry/docker-compose.yaml"
sudo docker compose -f "$HOME/nfa-telemetry/docker-compose.yaml" config
sudo docker compose -f "$HOME/nfa-telemetry/docker-compose.yaml" up -d
```

Set both keys under NFA's configuration lock, in one go: no editor should hold it
open, because every sign-in and page asks for it as well.

```bash
sudo docker exec nfa /usr/bin/flock -x /etc/nfa.conf.lock sh -c '
  sed -i --follow-symlinks "/^TELEMETRY_ENABLED=/d; /^PROMETHEUS_URL=/d" /etc/nfa.conf
  printf "%s\n" TELEMETRY_ENABLED=true PROMETHEUS_URL=http://127.0.0.1:9090 >> /etc/nfa.conf'
```

`/etc/nfa.conf` survives container recreation only when the
`nfa-system-config` volume from the persistent deployment is attached.

For a bridge deployment, replace the example URL with the reachable host
endpoint, and add `TELEMETRY_COLLECTOR_IP=` with the address by which the
switches reach the Docker host. When that address changes, write the new one before
the old one with its port (`NEW,OLD:4317`): **Enable Telemetry** then takes the old
one from the switches. **Enable Telemetry** offers that address
first; without it, the host of the URL, if that is an IPv4 address.

Then configure selected switches from **Telemetry → Configuration →
Enable Telemetry**. A switch that has pending, un-applied NVUE changes is
skipped with a `Failed: Pending un-applied NVUE changes` line; see
[enable on switches](README.md#enable-on-switches).

Useful checks:

```bash
sudo docker compose -f "$HOME/nfa-telemetry/docker-compose.yaml" ps
sudo docker exec nfa cat /etc/nfa.conf
sudo docker logs nfa
```

The stack does not follow an update of the NFA image. One that was copied from NFA 0.1.89 or earlier has 4318, 8889,
9090 and 9093 open on every address, and no limit for the size of the metrics, until you change the lines `ports` and
`--storage.tsdb.retention.size` as described above. Take over new versions of
its images from `docker-compose.yaml` of the source, and the settings of the
collector and the alerts when a release changes them. Since 0.1.87 the collector
forgets a switch that is silent for 90 seconds, and not after five minutes, and
three alerts are right on Cumulus Linux 5.10 to 5.12 too. When the collector ends with
`resource_to_telemetry_conversion is disabled`, its image is 0.166.0 or
newer and its configuration came with NFA 0.1.81 or older. Take over the new
files, together with changes of your own, and start both again:

```bash
git -C "$HOME/nfa-src" pull --ff-only
diff "$HOME/nfa-telemetry/config/otel-config.yaml" "$HOME/nfa-src/telemetry/config/otel-config.yaml"
diff "$HOME/nfa-telemetry/config/alert_rules.yaml" "$HOME/nfa-src/telemetry/config/alert_rules.yaml"
cp "$HOME/nfa-src/telemetry/config/otel-config.yaml" "$HOME/nfa-telemetry/config/otel-config.yaml"
cp "$HOME/nfa-src/telemetry/config/alert_rules.yaml" "$HOME/nfa-telemetry/config/alert_rules.yaml"
sudo docker compose -f "$HOME/nfa-telemetry/docker-compose.yaml" restart otel-collector prometheus
```

To disable safely, first use **Telemetry → Configuration → Disable Telemetry**
for the selected switches. Set the single `TELEMETRY_ENABLED` entry to `false`
under the same lock, then stop the host stack while preserving metrics:

```bash
sudo docker compose -f "$HOME/nfa-telemetry/docker-compose.yaml" stop
```

Only when metrics history should be permanently deleted, run:

```bash
sudo docker compose \
  -f "$HOME/nfa-telemetry/docker-compose.yaml" \
  down -v
```



## Removing NFA completely

This deletes NFA's Docker-managed configuration, monitoring history, private
AI state, uploaded images, SSH keys, and resumable job state. Inspect and
retain any backup you need before continuing. Host bind-mount source paths,
source checkouts, downloaded archives, and backup directories are outside
Docker's ownership and must be reviewed separately. On a Cumulus switch that
ran an older image with host networking, removing the container does not
remove the routing rule that image added; clear it as described under
[Management VRF](#management-vrf).

If the separate Docker telemetry stack was installed, remove it explicitly
before NFA. The `-v` option permanently deletes Prometheus/Alertmanager
history:

```bash
sudo docker compose \
  -f "$HOME/nfa-telemetry/docker-compose.yaml" \
  down -v
```

Inspect `$HOME/nfa-telemetry` afterwards and remove that host directory only
if its configuration is no longer needed.

For a Compose deployment, run `down` with the same Compose file, project
directory, and optional `-p` project name used during installation:

```bash
project_args=()
if [[ -n ${NFA_COMPOSE_PROJECT_NAME:-} ]]; then
  project_args=(-p "$NFA_COMPOSE_PROJECT_NAME")
fi

# Monitoring Compose deployment
sudo docker compose -f docker/docker-compose.yml \
  "${project_args[@]}" down -v

# OR: provisioning Compose deployment
sudo env DHCP_INTERFACE=eno1 PROVISION_SERVER_IP=192.168.100.200 \
  docker compose -f docker/docker-compose.provisioning.yml \
  "${project_args[@]}" down -v
```

Use only the command matching the deployment. For provisioning, replace the
interface and address with the original deployment values; Compose requires
them even while parsing `down`. `down -v` is important because Compose volume
names may have a project-name prefix.

For a direct `docker run` deployment:

```bash
set -Eeuo pipefail
containers=()
if sudo docker container inspect nfa >/dev/null 2>&1; then
  containers+=(nfa)
fi
# Previous and failed containers kept by the migration and the host updater.
for kept in pre-upgrade pre-update failed candidate; do
  while IFS= read -r name; do
    [[ $name == nfa-$kept-* ]] && containers+=("$name")
  done < <(sudo docker ps -a --filter "name=nfa-$kept-" --format '{{.Names}}')
done

volume_list=$(mktemp)
bind_list=$(mktemp)
trap 'rm -f "$volume_list" "$bind_list"' EXIT
# Volumes of an interrupted host update may belong to no container.
sudo docker volume ls -q \
  --filter label=io.nfa.host-update.container=nfa >> "$volume_list"
for name in "${containers[@]}"; do
  sudo docker inspect --format \
    '{{range .Mounts}}{{if eq .Type "volume"}}{{println .Name}}{{end}}{{end}}' \
    "$name" >> "$volume_list"
  sudo docker inspect --format \
    '{{range .Mounts}}{{if eq .Type "bind"}}{{println .Source}}{{end}}{{end}}' \
    "$name" >> "$bind_list"
done
sort -u "$volume_list" -o "$volume_list"
sort -u "$bind_list" -o "$bind_list"

if [[ -s "$bind_list" ]]; then
  echo 'Host bind-mount paths are NOT deleted automatically:' >&2
  sed 's/^/  /' "$bind_list" >&2
fi
if ((${#containers[@]})); then
  sudo docker rm -f "${containers[@]}"
fi
while IFS= read -r volume; do
  sudo docker volume rm "$volume" ||
    echo "Not removed, a container outside this list uses it: $volume" >&2
done < <(sed '/^$/d' "$volume_list")
```

The direct-run script discovers the actual named volumes rather than assuming
stock names, including volumes created by a migration or by the
[Docker host updater](#docker-host-updater). It only reports bind
mounts; back up and remove those host paths manually if they are dedicated to
NFA.

After either Compose or direct-run removal, inspect and remove the exact NFA
image tags that are no longer needed:

```bash
sudo docker image ls --format '{{.Repository}}:{{.Tag}}' nfa
sudo docker image rm nfa:latest
# Also remove each exact retained tag printed above, for example:
# sudo docker image rm nfa:pre-upgrade-20260708-120000
```

Downloaded archives, source/telemetry directories, and backup bundles
(`/var/backups/nfa-update-*` of the host updater, `~/nfa-container-backup-*`
of a migration) are not deleted automatically. They contain keys and
passwords. Review them individually.

## File transfer and shell access

The recommended bridge deployment publishes only the web UI. Use `docker cp`
and `docker exec` instead of exposing the image's known-password SSH service.

```bash
# docker cp (from the host machine)
sudo docker cp myfile.yaml nfa:/home/nfa/ansible/inventory/host_vars/

# interactive shell as the service user
sudo docker exec -it -u nfa nfa bash

# root shell for container administration
sudo docker exec -it nfa bash
```

The key for the switches belongs to the user `nfa`. The commands `nfa` and
`get-conf` go on as that user in a root shell, too; the other tools need the
first shell.

For remote administration, first connect to the Docker host through its normal
hardened SSH service, then run these Docker commands locally on that host.

## Useful Docker commands

```bash
sudo docker logs nfa                        # Container logs
sudo docker exec -it -u nfa nfa bash      # Shell as nfa user
sudo docker exec -it nfa bash               # Shell as root
sudo docker restart nfa                     # Restart (keeps data + SSH keys)
sudo docker ps -a --filter name=nfa          # Container status
```



### Built-in tools

Available inside the container shell:
`exa`, `nano`, `tmux`, `colordiff`, `dos2unix`, `bash-completion` (off until
`. /usr/share/bash-completion/bash_completion`),
`net-tools`, `bzip2`, `jq`, `git`, `curl`, `tcpdump`, `ansible`,
`ansible-playbook`, and `ansible-galaxy`. The controller baseline also includes
`netaddr`; project-specific lint/development tools are not part of the runtime
image.
