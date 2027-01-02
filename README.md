# NFA · Network Fabric Assistant

![NFA](html/png/nfa-banner.png)

NFA validates LLDP cabling and monitors Cumulus Linux switch fabrics.

[How NFA Works](https://aliaydemir.github.io/nfa-src/) is a three-minute animated
introduction.

NFA also carries **Pulse**, a 2:06 3D film with sound (About → Watch the film,
or the link under the login form; `/film/pulse.html`). Signed in, it is drawn
from that NFA's own fabric: its switches, one ring per topology layer, its
worst LLDP row as the miswired cable and its top predictive finding as the
port that skips a beat; the paths it traces run between two hosts of that
topology, and the drifted switch is a config-drift finding where there is
one. The Slack alert, the Ask-AI answer, the switch being provisioned and the
Ansible deploy are illustrations, and the film says so. Signed out, or before
the first topology, it shows an example fabric. The page needs no network
beyond the NFA that serves it.

This README and the [Docker deployment guide](DOCKER.md) are also inside NFA,
as its **Guide** (menu **Guide**, the link under the login form, or
`/guide.html`): the two files as chapters, with a table of contents, a search
and, on its start page, the usual tasks as cards. The **?** at the head of
the sidebar opens the part of the Guide that belongs to the page on screen.
An install, an update and the image copy the two files from the source they
are made from, so the Guide describes the NFA that serves it. It needs no
login and no network beyond that NFA.

> *NFA is an independent project. It does not contain, derive from, or incorporate any code from any NVIDIA product.*
>
> *This software is provided "as is" without warranty. Always test in a lab environment before deploying to production networks.*

## Docker

For Docker installation, persistent volumes, DHCP/ONIE provisioning, updates,
streaming telemetry, rollback boundaries, and removal, see the
[Docker deployment guide](DOCKER.md). It starts with
[three example commands](DOCKER.md#three-examples): a container without
volumes, one that keeps its settings and can be updated from inside, and one
that keeps everything.

For a standard `docker run` installation, the
[Docker host updater](DOCKER.md#docker-host-updater) replaces the image and
moves data to persistent volumes. The same host commands work for older
installations such as 0.1.50, even if Setup has no **Copy Commands** button.

Current images normalize the private Provision/config-write journal to
`nfa:www-data:700` on first start and preserve that ownership across volume
recreation. An immediate restart loop with
`could not secure persistent config-write journal directory` indicates an
older image or an incompatible host bind mount; update the image and use the
documented `nfa-provision-state` volume.

LLDPq images from 2.2.3 (built on or after 2026-02-11) through 4.2.4 add
a routing rule to a Cumulus switch when run with host networking. The switch
then stops answering on its in-band IPv4 addresses. LLDPq 4.2.5 fixed this
issue. NFA 0.1.0 includes that fix. To check a switch that ran LLDPq, run
`ip -4 rule show | grep '^100:'` on the switch and look for
`outbound via mgmt` in the container log, as described under
[Management VRF](DOCKER.md#management-vrf).

## Requirements (non-Docker install)

- **Ubuntu Server** 22.04+ (tested on 22.04, 24.04 and 26.04) — Python 3.9+ required
- **NVIDIA Cumulus Linux 5.x switches** reachable through their management IPs.
  Two of its releases do not take the questions of NFA well, by NVIDIA's release notes:
  - **5.11.0 to 5.11.4:** reading the optical modules (`ethtool -m`) can crash `switchd`
    (issue 4683602, fixed in 5.11.5). NFA leaves the optics of these switches out, and the
    PFC/ECN counters, for which NVUE reads the modules as well; the two reports say so.
    `READ_OPTICS_ON_5_11=true`, also under **Setup → Run NFA → Collection options**, reads
    them all the same
  - **5.19.0:** an `l1-show` that is ended early can leave memory behind (issue 5499127).
    NFA ends it after 20 seconds. Where the PHY columns of the BER page read `N/A` for
    that reason, raise `MONITOR_COMMAND_TIMEOUT_SECONDS` or set `SKIP_L1=true`
- SSH key authentication to all switches (Setup can distribute the key)
- passwordless sudo for the NFA service account and the switch login account
- a name of letters, digits, `.`, `_` and `-` for the account NFA is installed with:
  one like `user@corp.example`, as a joined directory gives it, is refused
- a server of its own: NFA takes port 80, and `www-data`, the account of the web
  server, gets administrator rights that another website there would have too.
  Where `/var/www/html` holds another website, NFA uses `/var/www/nfa`; another
  site of nginx on port 80 answers only to its own `server_name` then. An Apache there
  has to stop; the installer names its sites and asks before it changes anything. Other
  files in the web folder keep their owner and their mode, a program in `/usr/local/bin`
  with the name of one of NFA is kept as `NAME.before-nfa`, and the DHCP server that comes
  with the packages stays off until **Provision** starts it
- the nginx of Ubuntu, not the package of nginx.org
- a disk of its own for the results is a link, not a mount point: mount it outside of
  `~/nfa` and make `~/nfa/monitor-results` a link to it. An update has to move these
  folders and refuses a mount point

`install.sh` installs the normal runtime services and OS packages. Air-gapped
package details are covered under
[dependency management](#06-dependency-management).

### Network ports

| From | To | Port | For |
|---|---|---|---|
| browsers | NFA server | TCP 80 | the web UI, Console included |
| NFA server | switches | TCP 22 | everything NFA reads or changes on a switch |
| NFA server | switches | ICMP echo | `pping`, discovery, and telling a dead switch from one that refuses SSH; collections work without it |
| switches | NFA server | TCP 80 | ZTP script, configurations and Cumulus images |
| switches or their DHCP relay | NFA server | UDP 67 | DHCP, when Provision serves it |
| switches | NFA server | TCP 4317 | [streaming telemetry](#12-streaming-telemetry), when it is enabled |
| NFA server | internet | TCP 443 | updates from `github.com`, Slack, the AI provider; for the installation `registry.npmjs.org`, Docker and its images |
| NFA server | internet | TCP 80 | packages of Ubuntu, unless the server has another source for them |
| browser of an administrator | internet | TCP 443 | asks `raw.githubusercontent.com` whether a newer release exists, once a day if it gets an answer; no page needs it |

The installer leaves the firewall of the server as it is. Where `ufw` is active,
`sudo ufw allow 80/tcp` opens the web UI.

## Contents

- [Docker](#docker)
- [Requirements (non-Docker install)](#requirements-non-docker-install)
- [00 · Quick start](#00-quick-start)
- [01 · What it does](#01-what-it-does)
- [02 · Analysis coverage](#02-analysis-coverage)
  - [02a · EVPN multi-homing](#02a-evpn-multi-homing-analysis)
  - [02b · Fabric search](#02b-fabric-search-live-queries)
  - [02c · Device details](#02c-device-details--command-runner)
  - [02d · Tracepath](#02d-tracepath)
  - [02e · Duplicate detection](#02e-duplicate-address-detection)
  - [02f · Ask-AI](#02f-ask-ai-admin-only)
  - [02g · Lifecycle and Analysis Scope](#02g-switch-lifecycle-and-analysis-scope)
  - [02h · Console](#02h-interactive-console-admin-only)
  - [02i · Fleet Commands](#02i-fleet-commands-admin-only)
  - [02j · Machine-readable exports](#02j-machine-readable-exports-public-api)
  - [02k · BMC connections](#02k-bmc-connections)
  - [02l · NetAgent](#02l-netagent-ai-agent-add-on)
  - [02m · Predictive health](#02m-predictive-health)
  - [02n · Assets, configs, transceivers](#02n-assets-device-configurations-and-transceivers)
  - [02o · LLDP pages](#02o-lldp-results-problems-and-archive)
  - [02p · Fabric dashboard](#02p-fabric-dashboard)
  - [02q · Topology maps](#02q-topology-maps)
- [03 · Configuration files](#03-configuration-files)
  - [03a · Inventory & Bootstrap](#03a-inventory--bootstrap-admin-only)
  - [03b · Guided Setup](#03b-guided-web-setup-setup-page)
  - [03c · IPv6 support](#03c-ipv6-support)
- [04 · Cron jobs](#04-cron-jobs-auto-setup)
- [05 · Update](#05-update)
  - [What each release changed](CHANGELOG.md)
- [06 · Dependency management](#06-dependency-management)
- [07 · Disk usage](#07-disk-usage)
- [08 · SSH setup](#08-ssh-setup)
- [09 · CLI tools](#09-cli-tools)
- [10 · Authentication](#10-authentication)
- [11 · Alerts & notifications](#11-alerts--notifications)
- [12 · Streaming telemetry](#12-streaming-telemetry)
- [13 · Troubleshooting](#13-troubleshooting)
- [14 · Provision](#14-provision-ztp--device-management)
- [15 · Ansible Integration](#15-ansible-integration)
- [16 · License](#16-license)

## [00] quick start  

``` 
git clone https://github.com/aliaydemir/nfa-src.git
cd nfa-src
./install.sh 
```

The installer ends with the address of the web UI, the first logins and the
next steps. Log in to the server again before you run `nfa` there: your account
is now in the group `www-data`, and a shell that was open before is not.

## [01] what it does

- validates LLDP and monitors switches every 10 minutes
- collects BGP/EVPN, EVPN multi-homing, optical, BER, PFC/ECN, link-flap,
  hardware-health and system-log data
- draws the cabling as LLDP reports it, beside the plan. **No LLDP** marks an expected link with a blue line (dashed on Topology v1 and v2) when an up port was successfully scanned and reported no neighbor. The legend counts each physical link once. The [topology maps](#02q-topology-maps) also list every wiring problem with its ports, rack and unit, and what changed between the scans.
- auto-refreshing, generation-consistent web dashboard snapshots (see
  [Fabric dashboard](#02p-fabric-dashboard))
- live network tables (MAC, ARP, VTEP, Routes, LLDP neighbors)
- imports versioned P2P/IPAM design workbooks and generates NFA bootstrap files
- tracepath: visual path tracing between any two IPv4 addresses (intra-VRF, inter-VRF, external)
- device details page with command runner
- predictive health: ports, congestion points and hardware that are likely to
  fail in the next 24 to 72 hours, before an analyzer reports them
- optional **NetAgent** add-on, the AI agent for the fabric, installed from Setup
- responsive web UI with an off-canvas mobile navigation sidebar
- the address bar names the open page (`/#/monitor-results/bgp-analysis.html`): F5 stays on it,
  and a bookmark or a link that is sent leads to it, after a login when one is needed
- a table row that opens its details by a click opens by keyboard as well: Tab reaches the
  first row of a table, the arrow keys the others, Enter opens and closes one
- the **Guide**: this README and the Docker guide inside the web UI, searchable,
  with a link from every page to the part that describes it
- dark, light or system-following theme, chosen with the button at the foot of the
  sidebar and kept per browser; the light theme is the dark design with its
  colours turned over, so every page and generated report follows it

## [02] analysis coverage

- **bgp neighbors**: state, uptime, prefix counts, health status, and the keepalive/hold timers each session runs with. A session that still runs with the timers of an older configuration is marked (BGP agrees on the timers when a session comes up, so a changed timer applies after the session is reset); the row details and the flap events name the reason of the last reset. 
  A session that is `NOT UP YET` (`WAITING` in the export) is none of them: no scan has seen it up, nor FRR, and its port has had no link since the
  switch started, as the one to a switch that comes next month. It counts as no problem; with a link, or once it was up, it is
  one. A session that somebody has shut on one switch is a warning there and at the other end, which says where
  (`Shut down on leaf-03`); for a switch that has no session with another switch left in that VRF it is critical, unless the
  switches that have shut it go on with the others: then it was taken out itself. A neighbor that is no switch of the inventory, such as a server that speaks BGP, a firewall or the
  router of a provider, is critical for a day and a warning after that. One that tells no name over BGP, as most routers, stays critical.
- **sessions without BFD**: an established session whose BFD is down (`BFD DOWN` beside its state) is a
  warning once two scans in a row see it. Something drops the packets of BFD: the session ended once, came
  back without it and looks as before, but when the neighbor dies that is noticed after the hold time only.
  Two switches of `devices.yaml` need not have had it before; of a server or a firewall it counts only when
  its BFD worked before and for a week, as a host that does not speak BFD has lost nothing. The details of the row say it of these too
- **sessions without prefixes**: an established session that brings no prefix any more, though
  it did before, is a warning once two scans in a row see it. A route filter that takes everything
  looks like that: the session stays up and the way is gone. It ends when prefixes come
  again; after a week that is how it is. A session that never brought any is none. Neither is
  one with a neighbor that is not in `devices.yaml`, as a server or a firewall, while another
  one of the same AS brings prefixes: of the nodes of a cluster those announce a service that
  run it, of two firewalls the active one
- **evpn summary**: VNI counts (L2/L3), Type-2/Type-5 route analysis
- **isolated VNIs**: an L2 VNI for which a switch has no remote VTEP, though other
  switches carry it, is critical when it is still so after five minutes, as a rule in
  the second scan. A VXLAN interface that is down looks like that: the
  BGP sessions stay up, and the hosts of the VLAN reach nobody behind the other
  switches. An MLAG pair with one VTEP address counts as one switch, and the same number
  in another fabric does not count: the switches of a fabric are those that EVPN sessions
  connect. When only two switches have the VNI, both are named,
  once they have reached each other before. Where BUM traffic is not replicated to
  each VTEP (multicast, or flooding switched off) a VNI without hosts has no remote
  VTEP, so none is judged
- **evpn multi-homing**: ESI correlation across PEs, DF/non-DF election,
  bond/LACP member state and LACP rate (fast or slow, of the switch and of
  what the far end asked for), bypass activity, VNI consistency and BGP ES
  state
- **mlag**: the pairs of the fabric from clagd and the bonding driver of both
  switches (menu **MLAG**, the EVPN-MH report opened with `?view=mlag`, so it
  is collected and refreshed with it): peer alive, backup link, roles, system
  MAC and peerlink; each MLAG interface dual or single connected, with
  conflicts and proto-down; LACP state and rate of both ends; and how often a
  bond went down against how often its member links failed (counters since
  boot): a bond that is lost while its links stay up is lost to LACP
  timeouts, not to the links
- **duplicate address detection**: duplicate IP/MAC detection via EVPN DAD + MAC-mobility sequences, with severity, quiesced/aged lifecycle, and per-port interface descriptions (see [02e])
- **optical diagnostics**: power levels, temperature, bias current, link
  margins, unplugged modules and ports whose diagnostics are unavailable.
  RX/TX power, temperature and voltage are graded by the limits the module
  prints for itself when its table is valid, by generic limits otherwise
  (see [Optical module limits](#optical-module-limits)).
  Active optical cables are monitored like transceivers; copper cables and
  copper SFPs are not listed (see [Optical port states](#optical-port-states))
- **link flap detection**: carrier transitions on every physical switch port (`swpN` and breakout sub-ports `swpNsM`) and bond, with time-windowed flap counts (30 seconds to 24 hours). VLAN sub-interfaces (`swp6.100`) are not counted: they copy the carrier state of their parent port, so the parent's row already covers them. A port that no longer exists on a switch (breakout change) leaves the page, the export and the stored history only when a second complete carrier collection from that switch does not list it either; if the same name returns later (split, then merge) it starts from a new baseline, without its earlier counter and flap history. One short listing (switchd restarting, a breakout being applied) removes nothing, and neither does a collection that reports an inventory error or a malformed row.
- **Link error / BER**: the share of errored frames in the worse direction from interface counters (`1 in 200 frames`: a warning from 1 in 1,000,000, critical from 1 in 10,000, both only with at least 10 errored frames in the sample; on a link with little traffic they may come within an hour, when every sample in a row is over 1 in 10,000), plus separately graded raw/effective PHY BER and PHY symbol-error deltas. A grade that the frames gave stays, with the time of its sample beside it, until the errors have fallen to a tenth, seen over as many frames as would have had 100 of them, for a day at most. The grade of a bit error rate ends below half its limit. Without that a port near a limit would be critical and good again with every collection. Any new PHY symbol error is a warning; critical is 1,000 or more in ten minutes, so the count of a longer gap between two collections is judged by its rate. Only physical ports are analysed: `swpN` and breakout `swpNsM` (and non-Cumulus NIC names such as `eth1`); a VLAN sub-interface such as `swp6.100` is never a BER row. A port without new packets, errors or drops since the previous collection, and whose L1 data shows no live link, is listed as `IDLE` under **Not Graded** and is not counted as awaiting a traffic sample: it is unused or its link is down, also when it went down in the middle of a sample. A grade needs 1,000 packets. Until they have passed, a port keeps the grade of its last complete sample with the time of that sample beside it, for a day at most; a port without one, also after its link was down or its counters were reset, stays `UNKNOWN`. When a port leaves a switch (breakout split, merge back, rename), its BER baseline and history are dropped after the next complete interface-counter collection of that switch that still lists a physical port, so a re-created port starts with a fresh baseline; a collection without any physical port (switchd stopped) drops nothing. A frame-counter reset also restarts the PHY symbol-error comparison.
- **PFC/ECN**: telemetry-free per-port analysis of traffic-class 3 ECN
  marks, transmitted frames, unicast-buffer/WRED discards, and
  switch-priority 3 RX/TX pause frames. The first usable sample establishes a
  baseline; later samples show reset-safe deltas, average rates, ECN-mark
  percentage, and combined discard delta. Missing counters remain unavailable
  rather than becoming zero, and the page applies no arbitrary
  warning/critical thresholds.
- **hardware health**: cpu/asic temperatures, memory usage, fan speeds, psu
  efficiency, plus explicit Unknown coverage for unreachable/uncollected devices.
  A fan outside its limits is a warning: one that the switch itself calls `low` or
  `high`, and one that it calls `ok` and that runs more than 30 % outside of them, the
  most a switch tolerates. One that stands still, is bad or missing, or turns at less
  than half of its lowest speed or of the speed of the others, is critical. A bay without a
  power supply is critical by its fan when NFA has seen a supply in it, for it was pulled or
  has died. One that never had any is a warning of this page and goes out in no message: no
  release of Cumulus Linux says that a bay is empty on purpose. On a server that was updated
  from NFA 0.1.89 or earlier nobody knows that for the bays that were empty then: open the row of the switch and
  press **Empty on purpose** once. The mark ends by itself when a supply is put in. The efficiency is
  judged where a supply reports it and delivers at least a fifth of its rating;
  below that it stands on the page only, and is empty in the export.
  Temperature sensors that the switch calls `high` are a warning, `critical`
  ones and a leak of the coolant are critical. A disk (`/` or `/var`, and `/run`, which
  is memory and without which no service starts) is a
  warning from 90 % and critical from 95 %, the limits the switch has for its
  own log, of its space and of the number of its files (inodes): when those are used
  up no log is written and no configuration saved, and `df` says that there is room. A
  disk that became read-only, as the kernel does with one that has errors, is critical: the
  switch goes on forwarding, and starts with an old configuration or not at all. A
  clock that is not synchronized, or that no time service sets, is a
  warning after 30 minutes, which says how far it is from the clock of this server
  ("3 minutes ahead"), from one minute on. A service that starts with the switch and is not running
  stands there by name: `frr` and `switchd` are critical, `nvued`, `lldpd`, `clagd`,
  `neighmgrd`, `rsyslog` and the DHCP relay of each VRF (`dhcrelay@RED`) a warning. One
  that somebody has switched off is not missed, and neither is `clagd` on a switch without
  MLAG. `nvued` and `lldpd` are a warning as well when they run and do not answer: no
  configuration can be applied then, and the ports of the switch have no neighbors. From
  Cumulus Linux 5.10 on a switch judges its own health (`nv show system health`). When two
  scans in a row find it "Not OK" for a reason that has no row here, that is a warning with
  the reason: `The switch says: hw-management-tc is inactive`, the service that turns the fans
  up as the switch gets hot, or an ASIC that started again because it was too hot, for a day. It says
  nothing of a voltage: NVUE calls rails of healthy switches failed on several models.
  Of a virtual switch nothing is taken, as half of these services do not run there
- **system logs**: critical/error/warning/info counts with current-device
  coverage and per-device findings. A bond that loses a link is a warning, as every
  server that restarts writes that; the bonds of three servers or more within ten
  minutes, as of a rack without power, the peerlink of an MLAG pair and the last link of
  a bond to other switches are critical. Every section of the sample holds the
  newest lines a switch wrote; the trail the collection itself leaves in the
  journal (its `sudo` calls, a login that found the login record locked by
  another one) is not counted among them. The two lines its SDK writes each time
  two readers ask for the port counters at once (`sx_sdk ... BULK_COUNTER`)
  are counted and left out of it, so that they cannot fill it; the report
  says how many there were. On a virtual switch the `Failed to read VPD data`
  lines are left out as well: it has no VPD to read, and no What Just Happened,
  whose channels NVUE looks for. Of the lines that differ only in their numbers
  (an interface name and an address are no numbers) a section holds the
  newest three, and the newest of them says how many more like it the switch
  wrote: `+7,197 more like this` in the report, `repeats` in the export.
  A line is kept up to 1,000 characters and says how many more it had;
  an entry of several lines, such as a traceback, is shown by its first.
  A command run with `sudo` is no finding by the words in it
  (`systemctl reset-failed`); one that sudo refuses is an error
- **topology validation**: lldp neighbor verification against expected topology
- **event timeline**: one chronological, cross-domain feed (`/timeline.html`)
  of route drops / disappeared VRFs, config drift, link flaps, BGP down-count
  transitions, ISO-stamped critical/error log lines, and when a problem began
  and ended: a switch that does not answer, a fan, a supply, a temperature, a
  service that is not running, a port with errored frames, a broken MLAG pair, a
  VNI that reaches no other switch, a BGP session without its prefixes or its BFD, a cable that
  is not where the design has it, a link of the design that was up and is down in two
  scans in a row, a port that the switch itself has shut, a link whose
  ends differ in MTU, speed, FEC or autoneg, a port without a VLAN of its
  configuration, a switch in maintenance mode, a switch that does otherwise than its own
  configuration says, configurations that disagree, optics at their
  limits, and discards; with an
  activity histogram, range/domain/device filters and CSV export. What was wrong
  before the first scan began at an unknown time and is not there. An IP address that two
  machines answer for, a MAC address at a server port of two switches, a possible loop and
  a critical segment of EVPN Multihoming stand there for each of their switches.
  A BGP drop stands at the time FRR gives for it, beside its log lines; most other
  events have the time of the first scan that saw them, so which of two in the same
  scan came first is not known. A log line that a switch keeps writing, such as the
  error of a session whose other end is shut, has six rows in a day and then at most
  one an hour, which says so. Analyzers publish
  compact per-domain sidecars under `monitor-results/events/` (capped at 2000
  events of each kind / 30 days; best-effort, outside the analyzer rollback
  transaction), so the page stays lightweight at any fabric size. Detail
  panels on the Routes and PFC/ECN pages additionally render inline
  trend sparklines from the per-device history shards.
  What three or more devices report in the same collection is **one row**
  (same event, at most two minutes between two of them, ten minutes in all):
  a stalled control plane or a deploy shows up as "BGP session flap, 42
  devices" instead of 80 rows, and a click lists the events. A row of log
  lines shows the line that most of the devices wrote. The **Grouped**
  button switches this off, and so does the filter of the Device, Object or
  Detail column; a device filter lists every event of the device. **Download CSV** has
  every event of a group.
  **Fabric Deploy runs** are events of the System domain: the deploy playbook
  of the Ansible project leaves `backups/<run>/<host>-result.json`, and a
  result that changed a switch becomes "Config deployed" (one that did not
  end as applied "Config deploy failed"), whether the run was started from
  the Fabric Deploy page or from a shell. What a switch reports in the 20
  minutes after its deploy carries an **after deploy** mark. A run whose files
  the collection account may not read is named in the collection log.
- **config drift**: change tracking over the collected `nv config show -o
  commands` exports. get-conf keeps only the current file per device, so the
  analyzer maintains its own per-device baseline copy, diffs every new
  collection against it, and records drift events (detected time, +/- line
  counts, capped unified-diff excerpt; 90-day retention). The first sighting
  of a device establishes its baseline silently, and unreachable devices keep
  their last-known-good file, so collection failures never appear as drift.
  The head of the report names the time of the newest collection (`configs:`);
  a change made after it is counted once the next one has run.
- **routes**: per-device / per-VRF route-table metrics derived from the
  fabric-scan kernel snapshots (`ip route`, per VRF): totals, protocol
  breakdown (bgp/kernel/static/other), ECMP route count and widest nexthop
  group, plus per-VRF ARP counts. A compact per-device history shard drives
  delta columns; sudden drops (>20% loss on tables with >=50 routes between
  consecutive samples; when a tenant's VRF lost only routes to single hosts, one
  scan later and only if other switches still have them) and VRFs that disappear while a device is still reporting are flagged as
  anomalies (30-day event log). A VRF whose BGP routes
  are all gone stays critical until some are back, for a week at most, and
  counts as an anomaly for as long; a VRF that is gone from the device is shown
  for a day.
- **fabric check**: link-level consistency between LLDP-connected neighbor
  ports. Running MTU and negotiated speed are captured per port (sysfs, zero
  extra SSH) during the LLDP stage and published in the neighbor sidecar,
  along with best-effort active FEC encoding and auto-negotiation state
  (read-only ethtool queries on carrier-up ports); the analyzer joins both
  ends of every observed link between managed devices and flags MTU, speed
  and FEC mismatches (critical) and autoneg mismatches (warning), plus ports
  whose running MTU differs from their explicit configured `link mtu`
  (warning, NVUE ranges like `swp1-48` are expanded; platform defaults are
  never inferred; the file that NVUE writes on the switch says which that is, without a
  line for 9216, its default, and the collected configuration alone only where that file
  was not read, so that a planned change is no finding until the next collection). A port on which the bridge lacks a VLAN that the
  configuration gives it is critical: the link is up, and the host behind it
  reaches nobody. Both sides come from the switch in the same second,
  `/etc/network/interfaces` and `bridge vlan show`, for bridge ports, bonds and
  VXLAN interfaces that are up and have no 802.1X; it counts when two scans in a
  row see it. In a file that somebody writes by hand, a port counts that has an
  `iface` stanza of its own: what a range or a glob makes of the others is not
  judged, and of a file with a template (`%for`) nothing. A file that was changed
  and waits for `ifreload -a` looks like a missing VLAN. A switch in the
  maintenance mode of NVUE (`nv set maintenance unit <unit> mode enabled`, Cumulus
  5.13 and later) is a warning once two scans have seen it, with the time since when:
  the other switches route around it while all of its sessions stay up, or its ports are
  shut, and nothing else says that somebody forgot to switch it off. A switch that does
  otherwise than its own configuration says is named with what differs, see
  [below](#a-switch-that-is-not-as-configured). Last, the collected
  configurations are compared with each other (critical). Every switch of a VNI needs the same
  gateway address, MAC address of the gateway, subnet and VRF, and every switch of a VRF the same
  L3VNI: where one leaf has another one, a server reaches nobody behind that leaf and works
  behind all others (`VNI 100102: gateway 10.1.102.253/24 on leaf-03, 10.1.102.254/24 on 3
  others`). One switch alone may have a router ID and a VTEP address, and one link a link net
  (/30, /31, /126, /127), among the switches that BGP sessions connect: one without any session, which
  stands prepared to take the place of another, has nothing twice. A leaf is compared with those that
  have a spine in common with it, by their EVPN sessions: two sites or two pods may have gateways and
  L3VNIs of their own. Leaves without a spine are compared with all that sessions connect, and there
  one that is alone with its value is a fault. Several leaves with two differences at once, another
  gateway and another L3VNI, are taken for another site. The name of a VRF may differ where the L3VNI is the same; the shared VTEP
  address of an MLAG pair, an anycast loopback and a link net of another VRF are no fault. The
  configurations are collected twice a day: the page has a mistake after the next
  collection, and a message follows when the one after it has it too, so that a change that
  goes from switch to switch is none. Drivers that do not
  disclose their active FEC
  ("Not-reported") are skipped instead of fabricating mismatches. A check
  that compared no link shows N/A on its card instead of a clean zero. An
  informational fabric-wide MTU distribution table makes outliers obvious.
  VLAN sub-interfaces (`swp6.100`) are not ports: the LLDP stage leaves them
  out of the per-port status, speed, MTU and FEC/autoneg capture, so they
  appear neither in the checks nor in the MTU distribution.

### A switch that is not as configured

Somebody typed a command on a switch, or a change was applied by half. Its configuration looks
right, its ports and sessions are well, and the switch does something else. **Fabric Check** names
what differs, as `NOT AS CONFIGURED`, when two scans in a row have seen it. At each scan every switch
compares itself with its own files, which takes it a fraction of a second:

| Finding | Severity | What is compared |
|---|---|---|
| Address missing on the interface | critical | the `address` lines of `/etc/network/interfaces` with what an interface has that is up |
| Interface shut by hand | critical | the interfaces that `/etc/network/interfaces` starts (`auto`) and does not want down (`link-down yes`), with what somebody has shut since (`ip link set swp5 down`); not while the switch is in maintenance mode |
| Gateway with another MAC address | critical | the address after `address-virtual` with the one that the gateway of the VLAN has: a host that moves to another switch goes on sending to the one that it learned |
| Firewall rule typed by hand | critical when it drops packets, else a warning | the rules of `iptables`, `ip6tables` and `ebtables` with the policy files in `/etc/cumulus/acl/policy.d` |
| Route typed by hand | critical when it drops packets (`blackhole`), else a warning | the routes that no protocol has added, with `/etc/network/interfaces` and `/etc/rc.local`; not those of the VRF `mgmt` |
| Kernel setting differs from its file | critical when the switch routes no IPv4 or IPv6 any more, else a warning | `ip_forward`, the forwarding of IPv6 and the two settings that spread the traffic over equal paths, with `/etc/sysctl.d` |
| FRR runs something else than its file | a warning, critical for a route that drops | what FRR runs with `/etc/frr/frr.conf`, by FRR's own comparison |
| Own host routed to another switch | a warning | a host at a port of the switch whose address a route of BGP sends to another one, from the tables of the fabric scan |
| MLAG priority differs from its file | a warning | the priority that `clagd` runs with (`clagctl priority`) with `clagd-priority`: the two switches may have changed their roles |
| ARP suppression is off | a warning | a VXLAN interface that answers no ARP request itself, and whose configuration does not say `bridge-arp-nd-suppress off`: each request goes to every leaf of the VNI |
| Switch calls itself by another name | a warning | the name of the running switch with `/etc/hostname`: the lines that it sends to the log server carry the other one. Not where the DHCP server gives the name |
| File changed by hand | a warning | the files that NVUE writes with the checksum in their head, and `frr.conf` when `write` in vtysh has replaced it; the change counts when its service or the switch starts again, and the next apply takes it away |
| Saved configuration differs from the applied one | a warning | `nv config diff startup applied`: the next start of the switch loads the saved one |

- No password, secret or key leaves the switch, and neither does the content of a file. Of FRR the
  line stands there without it, `neighbor swp1 password [hidden]`. Of a configuration that was not
  saved, such lines are counted only.
- FRR does not print what is so without the line, such as a default. What its file has and FRR does not
  print is a finding when FRR printed it at an earlier scan with the same file; a few lines that it always
  prints (`advertise`, `route-target`, `network`, `redistribute`, `ip route`) are one at the first scan too.
  A file that was written in the last five minutes is not compared yet.
- A firewall rule is found by a port, an address or a number in it that no policy file has. One that
  names only what a policy names as well is not found. Left out are rules of Docker and of BGP FlowSpec, and
  those of a port with 802.1X.
- A file that you have told NVUE to leave alone (`nv set system config apply ignore <file>`) is no finding,
  and with `nv set system config apply overwrite controlled` no file is. That counts once the configuration
  was collected again, twice a day or with **Collect Configs**.
- **Enable Telemetry**, **Disable Telemetry** and **Set hostname** of NFA apply and do not save. On a switch
  without `auto-save`, which is off where the configuration does not name it, that is a finding too, and the
  next start of the switch takes the setting away: `nv config save` there.
- It needs the passwordless sudo of the switch account. A part that could not be read keeps what it
  said before.

### PFC/ECN report

The report distinguishes quiet, ECN, PFC, combined ECN+PFC, discard,
baseline, reset, missing-data, and collection-failure states. It includes a
Metric Guide, device/status/text filters, clickable summary filters, sortable
columns, and CSV export of the visible rows. Until Cumulus Linux 5.9 a switch
counts ECN marks for the whole port, not per queue; the report shows that count.

## [02a] EVPN multi-homing analysis

Access via the **EVPN-MH** menu
(`/monitor-results/evpn-mh-analysis.html`).

The analyzer correlates Ethernet Segment Identifiers across local PEs using
NVUE, FRR/BGP ES-EVI state, Linux bond/link details and per-member LACP state.
It reports:

- **Healthy** — both PEs and bonds are operational, LACP is synchronized,
  remote ES state is present and exactly one PE is DF
- **Bypass** — LACP bypass is actively forwarding; dual-DF behavior is treated
  according to bypass semantics rather than reported as an ordinary conflict
- **Inactive** — one or more local ES bonds are down
- **Warning** — orphan ESI, missing remote ES, unsynchronized LACP, missing BGP
  ES state, or a VNI that one of the switches lacks (`leaf-06 lacks 10030`), as
  between the two steps of adding a VLAN: critical when it lacks it for more than a day
- **Partial data** — a switch of the segment was not read in this scan. The card
  of all segments says how many there are
- **Critical** — inconsistent BGP VNI state though all switches of the segment have
  the same VNIs, or dual/no DF while every remote PE is active and bypass is not active. A segment on more than two switches is no fault

Summary cards filter the device-first table by health, bypass, inactive,
inconsistent and orphan state. Expanding a row shows both PE attachments and
member-level MII/synchronization/bypass evidence. Missing device collections
remain visible through a partial-coverage banner and are never converted into
healthy zeros. Each PE panel shows the **LACP rate** of the bond (fast or
slow) and, when it differs, the rate the far end asked for.

### MLAG

Access via the **MLAG** menu
(`/monitor-results/evpn-mh-analysis.html?view=mlag`). It is a second view of
the same report: the collector sends the state of `clagd` and the bonding
files of the kernel with the EVPN-MH data of every device, so both views come
from one collection and `SKIP_EVPN_MH` switches both off.

One row per MLAG pair, the primary first:

- **Healthy** — both switches see the peer alive, the backup link is active,
  the peerlink is up and every MLAG interface is dual connected, or `DOWN ON BOTH` switches (`DOWN`
  where only one of them was read): a bond that waits for its server: no cable of it has a link, and it was not up
  since the switches started, nor in a scan of the last week
- **Warning** — inactive or missing backup link, an MLAG interface that is single connected, or
  down on one of the two switches or on both after it had a link, a conflict that `clagd` names, of one interface (it keeps the bond
  up) or of the pair (`Peerlink MTU mismatch between clag peers`), bonds that
  it holds down after its start (`init-delay`), LACP not fully synchronized, an LACP
  rate that differs between the two switches, a peer switch that is not in the inventory, or one that
  was never seen (`border-01 has never seen its peer`) and whose peerlink never had a link: the second
  switch of the pair is still to come
- **Partial data** — the peer switch was not read in this scan, and the other
  one sees it and has no finding
- **Critical** — the peer is not alive, both switches hold the same role, the
  system MAC differs, the peerlink is down, or `clagd` holds a bond down for
  another reason (`proto-down`)

A pair with a warning or a critical finding counts as an open issue of the dashboard and is told
on Slack: in the summary, and in immediate mode with a message of its own
(`MLAG Pair Broken`, `MLAG Pair Warning`, `MLAG Pairs Recovered`).

Expanding a row shows both switches (role, priority, backup, system MAC,
peerlink with its members) and each MLAG interface on both of them: LACP
state, **LACP rate** (fast expects a partner frame every second and gives up
after 3 seconds, slow every 30 and gives up after 90), members up, and
**bond downs / link failures**. The last two are counters since boot: a bond
that went down more often than its member links failed was lost to LACP
timeouts or to a restart of the far end, not to the links. The view has its
own CSV download with one line per switch and bond.

## [02b] fabric search (live queries)

access via web UI: `http://<server>/search.html`

### global search
- search IP or MAC across **all devices** at once
- **name of a server**: the switches and ports it is connected to, as LLDP heard it in the last
  check. One that is switched off is named from the design (`topology.dot`), with what is at that
  port now: nothing, another device, or a port that is down
- **switch address**: an address of a switch itself (loopback, SVI, virtual
  gateway, routed port, management) is named first, with switch, interface and VRF
- **cross-reference**: IP → finds associated MAC, MAC → finds associated IP
- **bond expansion**: shows physical ports for bond interfaces
- **vxlan filtering**: excludes vxlan interfaces for real physical data
- **route best match**: shows how each VRF would route an IPv4 address (longest prefix match)
  - VRF-based grouping with colored badges
  - "No Route" indicator for VRFs without matching routes
  - Device consistency check (shows if all devices use same route); a click on a
    number such as "12/550 devices" lists them
  - Uses cached data for fast queries

### per-device tables

| Tab | Description | Data Source |
|-----|-------------|-------------|
| **MAC** | MAC address table | `bridge fdb show` |
| **ARP** | ARP/Neighbor table per VRF | `ip neigh show` |
| **VTEP** | Remote VXLAN tunnel endpoints with MAC, Type, State | `bridge fdb show \| grep dst` |
| **Routes** | Routing table with VRF tabs, ECMP paths, AD/Metric | `vtysh -c "show ip route vrf all"` |
| **LLDP** | LLDP neighbor discovery | `lldpctl -f json` |

### features
- real-time SSH queries to devices
- **VRF tabs** for route filtering (click to filter by VRF)
- **route best match**: when IP not found, shows best matching route per VRF
- sortable table columns (click headers)
- the LLDP tab lists neighbors by local port in natural order (`swp1`, `swp1s0`, `swp2`, `swp10`), ignoring case, until a column header is clicked
- search/filter support
- CSV export for MAC/ARP tables; the page shows the first 500 rows of these lists (200 MAC
  addresses of one switch), the file has all. **Routes** shows the first 100 routes of each VRF
  and has no file, nor have **VTEP** and **LLDP**
- "All Devices" mode serves results from the fabric-scan cache; single-device queries run live over SSH
- **fast subnet search**: cached-only queries for subnet patterns (e.g. `192.168.64`)

## [02c] device details & command runner

access via web UI: `http://<server>/device.html`

Above the tabs stand the **findings** of the switch: what the reports of the last scan
say about it, each with a link to its report. The topology maps show them as well.

### tabs
| Tab | Description |
|-----|-------------|
| **Overview** | Optical port health and log alert summary cards |
| **Ports** | Interface status with speed, state, neighbors; above it the ports that the switch holds down itself, with its reason (BPDU guard, link flap protection, port security, MLAG, link tracking) |
| **Optical** | SFP/QSFP diagnostics with power levels, temperature |
| **NVT** | Runs the read-only `nvt` helper with a 45-second timeout and displays a colorized interface summary: admin/oper state, speed, MTU, type, VLANs, VRF, LLDP neighbor/port, description, and IP addresses. It is loaded on first use and can be refreshed independently. |
| **BGP** | BGP neighbor status per VRF |
| **Logs** | The lines of the last scan by severity; a click lists the newest 100 of that severity from the journal of the switch. Below it a live tail. The files of syslog, FRR, switchd and NVUE are under **Command Runner → Logs & Debug** |
| **Config** | Displays `nv config show -o commands`, `nv config show -o yaml`, or `nv config diff`, with live filtering and download support. |
| **Command Runner** | Interactive command runner with templates |
| **Capture** | Live packet capture (tcpdump) with PCAP download |
| **cl-support** | Generate diagnostic bundles for TAC support |

### command runner features
- **pre-built templates**: organized by category with color-coded icons
  - System & Hardware (green)
  - Interfaces & Ports (blue)
  - Layer 2 / Bridge (purple)
  - BGP & Routing (orange)
  - EVPN & VXLAN (teal)
  - EVPN MH / Bonds (pink)
  - MLAG / CLAG (indigo)
  - Logs & Debug (red)
- **interface selector**: dropdown with all switch interfaces
- **VRF selector**: query BGP/routes per VRF
- **bond selector**: view nv bond details, system bond details
- **custom commands**: run any allowed command on device
- **output display**: formatted command output with auto-scroll

### packet capture (tcpdump)
- **interface selection**: auto-populated dropdown including VLANs
- **filter presets**: common tcpdump filters (ICMP, ARP, LLDP, BGP, etc.)
- **live mode**: real-time packet output with polling
- **PCAP mode**: capture to file and download for Wireshark
- **duration/count controls**: configurable capture limits
- **cleanup**: NFA's own captures in `/tmp` of the switch go after an hour, when the next one starts; delete all PCAP button

### diagnostic bundle (cl-support)
- **background generation**: runs `cl-support -M -T0` in background. Older bundles on the
  switch are removed when the new one is there; without a new one the page says why
- **status polling**: real-time progress indicator
- **download/delete**: manage bundle files directly from UI. A download leaves a copy on
  the server, for logged-in users only, until the first scan an hour later
- **page exit warning**: prevents accidental navigation during generation

### security
- commands are allowlisted diagnostics, with tightly scoped packet-capture
  and capture/bundle cleanup operations. `ifdown`/`ifup` are not accepted
  here: the Fabric Migration port bounce runs its own bounded script
- switch configuration commands are blocked
- the read-only forms accepted here and by Ask-AI include
  `ethtool --show-fec <port>`, `ip -d link|addr|route|neigh show ...`,
  `cat /sys/class/net/<if>/mtu`, and a line-start anchor in an FRR filter,
  as in `sudo vtysh -c 'show ip route | include ^B'`
- a command is refused when `mlxlink`, `onie-install`, `reboot`, `shutdown`,
  `ztp`, `nv set`, `nv unset` or
  `nv config apply|replace|save|delete|patch|edit|detach|history` appears
  anywhere in it, also as an argument or filter (whole words, any case):
  `nv show interface reboot` is refused, a filter for `rebooted` is not.
  The one exception is `nv show system reboot ...` (reason, history), which
  only reads. The Command Runner answers `Command is not allowed from Device Details`;
  Ask-AI names the word and shows the command as blocked in a dry run
- a pipeline filter may use `$` inside single quotes (`awk '{print $1}'`,
  `grep 'Established$'`) and a `/` in its pattern (`grep 10.0.0.0/24`);
  a `$` anywhere else, a file operand, an awk option, and awk's
  `ARGV`/`ENVIRON`/`SYMTAB` or any `@` (indirect calls) are refused
- a command that does not end by its deadline is ended on the NFA host and
  answered as timed out with the output it produced until then

> **Authorization:** Device Details—including NVT, Config, and Command
> Runner—is admin-only. Operators can use the shared monitoring and analysis
> views, but cannot open Device Details or execute device commands.

## [02d] tracepath

access via web UI: `http://<server>/tracepath.html`

trace the network path between any two IPv4 addresses across the fabric. uses cached fabric-scan data for instant results.

### features
- **source/dest IP input** with separate VRF selectors and auto-detect
- **swap button** to reverse source ↔ destination
- **3 scenarios**: intra-VRF, inter-VRF (border leaf + external gateway), external destination
- **the tables have the last word**: every path is checked switch by switch against the routes, the neighbor entries and the MAC tables. A whole way that they show beside another one is the one that is drawn. Where they break off, a warning names the switch and the reason: a VLAN that is not joined, a neighbor that does not answer, a switch without the VRF, a route that hands the traffic to a machine
- **gateways on other switches**: a host is shown on the switch that has its MAC address on a port, also when that switch only bridges: layer 2 leaves with the gateways on the borders (two of the three EVPN examples in NVIDIA's manual), access switches below a distribution pair. Two hosts of one VLAN are switched; for another VLAN the path leads over the **Gateway**, the nearest one when several switches have it. When no scanned switch has an address in the VLAN, the page says that another device routes it
- **other designs**: two sites or pods whose borders hand the VRF over, leaves that only have a default route, a downstream VNI that leads straight into another VRF, a static route to an appliance in a VLAN, an address that servers announce themselves (`/32`, for instance of a Kubernetes service), which ends at the **Next hop**
- **tenants with the same addresses**: an address counts in the VRF of the port that leads to it. The firewall of one tenant is not the gateway that another one has at the same address
- **two machines with one address**: a warning names both MAC addresses and the switches that have them at a port
- **switches that NFA does not read**, such as spines of another vendor or a leaf that never answered, are drawn when LLDP shows them, with a warning. A way that leads to one and not past it ends there, `Not read by NFA`
- **switches that did not answer the last scan**: their last tables count as long as the others still have a route to their loopback. When none has one any more, a warning says that the switch is off or cut off, and a host that is on a second switch is shown there
- **a host that is off**: its switch keeps the neighbor entry for hours; a warning says that no port has its MAC address
- **route leaks**: a route whose next hop lies in the destination's VRF is followed inside the fabric, on whichever switch it is, without the external gateway; the header names the leak
- **same-device detection**: local switching when source and dest are on the same leaf
- **dual-attached hosts**: a host on two switches (EVPN multihoming or MLAG, the same MAC address on both) is one hop that lists both switches
- **loopbacks**: the loopback address of a switch leads to its owner in VRF default. An address that a VRF has itself (`nv set vrf <name> loopback ip address`) leads to its switch in that VRF, also when both are the same address
- **addresses of a switch**: so does its address on a VLAN or a routed port. A virtual gateway that several switches share is reached on the first one on the way. The address of the management port is not traced
- **an endpoint that is cut off**: a warning names the port of an endpoint that its switch has shut, or that is not in the VLAN of its configuration. The neighbor entry and the routes stay for a while, and the path is drawn from them
- **ECMP link health**: shows up/down link counts on spine/core layers from LLDP data. A port that the route also uses, but where LLDP is silent, is missing in the path; a warning names it
- **VRF auto-correct**: if user selects wrong dest VRF, auto-corrects from ARP data
- **summary header**: source/dest IP, device, VRF, VRF path, hop count
- **incomplete data**: an external destination can still be traced while a switch has no current data; the result carries a warning. An address that only the default route covers is refused when it is private and a switch was not read at all: it can be a silent host of that switch
- **data age**: a warning appears when the last fabric scan is older than two scan intervals, or the LLDP data is older than two collection periods (at least 30 minutes for both)

### path visualization

| Scenario | Path Shown |
|----------|------------|
| **same-pod intra-VRF** | Leaf → Spine (ECMP) → Leaf |
| **cross-pod intra-VRF** | Leaf → Spine → Core → Spine → Leaf |
| **inter-VRF** | Source → Spines → Border Leaf → External GW → Border Leaf → Spines → Dest |
| **inter-VRF, leaked on the source leaf** | Source → Spines → Dest |
| **inter-VRF, leaked on another switch** | Source → Spines → that switch → Spines → Dest |
| **external dest** (8.8.8.8) | Source → Spines → Border Leaf → External Network → Dest |
| **same device** | Source Host → Leaf (local switching) → Dest Host |
| **gateway on another switch** | Source → Spines → Gateway → Spines → Dest |
| **an address that a server announces** | Source → Spines → Leaf → Next hop (the server) → Dest |
| **two sites** | Source → Spines → Border Leaf → Border Leaf → Spines → Dest |

### universal algorithms (no hardcoding)

all path discovery is based on graph analysis — no hardcoded hostnames, IPs, or naming patterns:

| Algorithm | Method |
|-----------|--------|
| **forwarding** | the winning route, the neighbor entry and the MAC table of each switch on the way, over tunnels and ports to where the address is |
| **tier detection** | LLDP neighbor degree analysis + BFS from leaves |
| **pod detection** | shared spine set intersection |
| **border leaf detection** | default route nexthop signature majority analysis; in a VRF on few switches, the routes are followed to the switch whose next hop is outside the fabric |
| **core detection** | cross-pod spine tier-2 neighbor bridging |
| **link health** | LLDP bidirectional link status counting |

works with 2-tier (leaf-spine) and 3-tier (leaf-spine-core) Clos topologies, and with a distribution or core pair above access switches.

not read: policy routing (`ip rule`), so traffic that it steers is drawn from the ordinary tables; what a firewall or another device between two VRFs does; IPv6.

## [02e] duplicate address detection

access via web UI: **Duplicate** menu (`/monitor-results/duplicate-analysis.html`)

The report correlates current FRR EVPN duplicate-address-detection (DAD)
output, EVPN mobility sequences, local FDB entries, LLDP neighbor data, IPv4
neighbor data, interface descriptions, and recent FRR duplicate logs.
EVPN-derived IP/MAC
findings are keyed by VNI—the fabric-wide L2 domain—so different per-observer
VLAN views cannot split one conflict into duplicate rows. The resolved access
VLAN is displayed when available. Kernel-only FDB/ARP evidence can fall back
to VLAN grouping, but an unknown VNI is displayed as `—` rather than being
fabricated from the VLAN number.

### finding types

| Finding | Meaning |
|---------|---------|
| **Active IP duplicate** | A current authoritative FRR IP DAD row has a recent duplicate event or its EVPN sequence increased since the previous analysis sample |
| **Address of a switch and of a host** | An address on the VLAN interface of one switch, and at the same time of a host behind a port, as when one digit of an address typed by hand is wrong. Who is behind that switch reaches the switch and not the host. It is an active IP duplicate once two scans in a row have seen it. An address that several switches have is the gateway of the VLAN; when a host takes that one, no switch notes it down |
| **Quiesced IP duplicate** | A current authoritative FRR IP DAD row is still present but is flat/old; after seven quiet days it is collapsed under **Show aged** and counted no more, though FRR keeps the mark until somebody clears it |
| **Confirmed MAC conflict** | The same MAC is currently LOCAL on edge ports of at least two switches. Bond/EVPN-MH attachment is excluded, and so are transit ports: a port whose LLDP neighbor advertises a switch port, a port that holds 16 or more MACs in that VLAN (bonds excepted), and a port whose MACs another monitored switch holds on two or more different ports |
| **MAC seen on several switches** | The same FDB observation without proof that the ports are edge ports, because LLDP neighbor data is missing, older than 24 hours, or holds no neighbor for one of the switches. Reported as WARNING on its own summary card and never counted as a confirmed conflict: it may be one host seen through an inter-switch link |
| **MAC DAD finding** | A current/latched FRR MAC DAD flag or recent FRR DAD event; a flag alone does not prove simultaneous owners |
| **Active MAC mobility** | A per-observer sequence delta meets the switch's configured DAD moves/window policy; the fallback policy is 5 moves / 180 seconds |
| **Historical mobility** | Below-threshold movement or an extreme but currently flat mobility sequence; shown separately and not counted as a confirmed MAC conflict |
| **Possible loop** | A MAC that is not a confirmed MAC conflict and does not participate in a current authoritative IP-DAD finding is classified as a loop candidate when it spans at least two endpoints and ten active-mobility, recent-DAD-event or confirmed-conflict signals of that VLAN are between switches that overlap; an MLAG pair is one endpoint and both of its switches are named. A MAC with an old DAD flag that no longer moves is none. While ten or more of them move, the start page counts one open issue for these switches, and one message names the VLANs and the switches. Where the switches freeze duplicates (`freeze` in the EVPN configuration), FRR pins the addresses of a loop after some moves: they are cut off, and the loop stays open until FRR does not list them any more |
| **APIPA / DHCP-failed** | IPv4 link-local (`169.254.0.0/16`) endpoints; the headline counts unique IPs fabric-wide while the table shows EVPN-synchronized sightings per switch/VLAN; 50 or more sightings in one switch/VLAN is critical; the `169.254.0.1` next hop that FRR pins on BGP unnumbered ports is not an endpoint and is not counted |

### edge and transit ports

A MAC behind an inter-switch link is LOCAL on both ends of that link, so the
FDB rule only counts edge ports. A port is a transit port, and is ignored,
when:

1. its LLDP neighbor advertises a switch port name (`swpN`, `EthernetN`, or
   slot/port notation such as `Ethernet1/1`, `Gi1/0/24` or `xe-0/0/1`), read
   from the observed-neighbor sidecar that the LLDP check publishes
   (`lldp-results/lldp_neighbors.json`);
2. it holds 16 or more MACs in the VLAN (bonds excepted); or
3. another monitored switch holds two of its MACs on two different ports,
   which means more than one device lies behind it.

A neighbor that advertises any other port name is an endpoint: a server NIC,
or the `eth0` management port of a switch. Tests 2 and 3 need no LLDP data,
so an upstream switch, router or firewall that does not speak LLDP, or that
advertises a name outside that list (`port1`, `ether1`, a bare number, a
two-word name such as `TenGigabitEthernet 1/1`, a SONiC port that carries a
description), is still recognized when its uplink carries 16 or more MACs of
the VLAN, or two or more MACs that another monitored switch holds on
different ports.

Known limits. Still reported as a confirmed conflict although nothing is
duplicated: MACs that two switches each hold on one port only, that is an
uplink that carries a single MAC of the VLAN (for example only the gateway),
and everything upstream of two chained switches when LLDP does not show the
link between them and the upper switch has no host of its own in the VLAN.
Not reported although a duplicate exists: a duplicate behind a port with 16
or more MACs in the VLAN; behind a port whose LLDP neighbor advertises a
switch port name (a host that names its NIC `swp1` or `Ethernet0`); behind a
multi-MAC port such as a hypervisor when another monitored switch holds the
port's other MACs on a different port, which is the normal picture in an L2
tier where the guests are visible through a trunk; and, inside one L2 domain,
while one of the two switches currently has the MAC on its trunk instead of
the host port, because the kernel keeps one FDB row per MAC and VLAN.

**Owner (local)** of a duplicate-IP row lists the ports a claiming MAC may be
attached to, by the same edge / transit rule. A transit port is listed only
when the MAC is attached to no port of a monitored switch, to show which way
the device lies. A MAC seen only across LLDP-proven links between monitored
switches is a switch interface, not an endpoint: an L2 switch below a gateway
pair learns the gateway SVI MACs on its uplinks, and the address stays an
expected gateway row. An uplink that is a bond is not recognized this way,
because LLDP neighbors are recorded on the bond members; a gateway address
learned over a bond uplink is still listed as observed.

If MAC rows read
`Seen on N switches (FDB only): edge ports not verified, no LLDP neighbor data`,
the LLDP check has not published `lldp-results/lldp_neighbors.json`. The LLDP
stage writes the file only after `topology.dot` has been read without error,
so fix the topology file and run the full `nfa` pipeline once before
`./monitor.sh --only duplicate`. With `SKIP_LLDP=true` nothing refreshes the
file: after 24 hours the rows read `LLDP neighbor data is stale`, and a
duplicate MAC on two host ports stays in this WARNING class instead of
becoming a confirmed conflict. A DAD or active-mobility row whose MAC the FDB
also shows on `swp` ports of several switches, without proof that they are
edge ports, keeps its class and ends with
`; also seen on N switches (FDB only): edge ports not verified, ...`, and a
confirmed row that lists more `swp` ports than were proven says so
(`Confirmed MAC conflict: LOCAL on edge ports of 2 switches (1 more switch not verified)`).

### features

- shows local and contender `switch:port` locations with interface descriptions when available
- keeps current IP DAD, confirmed MAC conflicts, MACs seen on several switches, MAC DAD evidence, and MAC mobility as separate summary counters
- lists a MAC that the FDB shows on several switches as a separate WARNING row when LLDP cannot show that the ports are edge ports; these rows are not part of the confirmed MAC conflict counter and are not collapsed under **Show aged**
- calculates MAC mobility deltas per observing switch and normalizes them against the configured moves/window policy
- treats counter resets and newly established baselines without creating negative deltas
- treats DAD disabled by FRR during EVPN multi-homing as an informational
  platform restriction, not as a standalone warning
- keeps a recent FRR DAD event visible but settled when its EVPN sequence is
  proven flat in the current cycle
- preserves short-lived IP owner-port context so fast-moving conflicts can still show both locations
- filters by summary card or device and hides aged findings by default
- the current **Download CSV** action exports the currently visible rows from all three tables (IP duplicates, MAC findings, APIPA) into one file
- the Thresholds dialog documents data sources, grading, EVPN-MH behavior, and targeted FRR DAD-clear commands

## [02f] Ask-AI (admin only)

Ask-AI combines the current collected fabric state with bounded, read-only
live checks. Responses can include an evidence panel with source freshness,
coverage, confidence, partial-result warnings, a time-bounded event timeline,
correlations, and the checks performed by the agent.

- **Analyze** performs an autonomous review of the previous 24 hours. A saved baseline is replaced only when collection is complete and current.
- Chat runs as a background job with live progress lines and a **Stop** button; long multi-round investigations are no longer bound by the request timeout.
- Suggested checks open **Commands** prefilled for administrator review; a command that changes
  a switch (`nv set`) is copied, and the Console of the switch opens. Ask-AI never executes them.
- Console suggestions can open the interactive Console for the selected device.
- `[AUDIT: <pack> <device|@role>]`, a line that the model writes in its answer, as the two below are, runs a named read-only audit pack (`bgp`, `evpn`, `optical`, `mtu-path`, `pfc`, `hardware`) in one SSH session per device and prepends a deterministic verdict block to the evidence.
- A question is given what the pages have of its subject, the worst first: of a switch that it names its cables, BGP
  sessions, tables and configuration, and of one that does not answer, who still hears it; of an address, a MAC or a server
  where it is; of a VLAN the switches that have it; and for hardware, optics, link errors, flaps and congestion the rows of
  that page. A switch may be written in any spelling (`spine2` for `spine-02`), with its name in the plan, or as one of several
  (`leaf-01 to 04`, `leaf-01, 02 and 03`). A slip (`spien-02`) is taken for the one switch that it can mean, and the answer says
  so. Of another name that this NFA does not have it is told so, and no other switch is asked in its place. What had no room is said, and so are the
  switches that a check on many of them left out (60 at most).
- The time that a question names decides how far back its timeline goes: an hour, six hours, a day, two days or a week. "Last
  night", "at 3 am", "since Friday", "on 28 December", "dün gece", "son iki haftada" and "seit gestern" are understood; without a
  word of when it is a day.
- `[P2P: <device>[:<port>]]` looks up the intended peer, rack/RU,
  transceiver and cable/bundle metadata from the active P2P design.
- `[IPAM: <ip>|<hostname>]` looks up intended address/subnet ownership and
  expected host BGP loopback/ASN data from the active IPAM design.
- Analysis findings carry **NEW** / **ONGOING** / **RESOLVED** badges (plus worsened/reopened) tracked across runs; a finding about a device that is missing from the current collection is never marked resolved. The analysis is given the findings it tracks, each with an id: an issue the model reports again under its id goes on as **ONGOING** however the model words it this time, as long as it is about the same device and category. A finding without an id is known by the words of its description, as before.
- Known-benign findings can be acknowledged with `suppress: <device|*|@role> [CATEGORY] <regex> [ttl=7d] [because ...]` and removed with `unsuppress: <id or fragment>`. Suppressions expire on TTL and auto-reopen when the finding's severity worsens past the acknowledged level.
- Recent fabric changes (24h git log of the Ansible directory plus running-config drift) are correlated into analysis and change-related chat questions.
- The analysis is told by name what is wrong now: on **Hardware**, a switch that does not answer, MLAG pairs, EVPN Multihoming segments, **Fabric Check**, duplicate addresses, optics, PFC/ECN discards and switches whose PFC/ECN counters could not be read (15 of each kind, the critical ones first), cables, lost BGP neighbors and ports with link errors. Reboots, restarted services and hardware problems that began or ended are events of the timeline.
- The timeline covers its whole window for BGP and link errors. Their histories hold eight and two hours at one scan in ten minutes; what is older comes from the events of the **Timeline** page.
- The timeline has the events of cables, MLAG, EVPN Multihoming, Fabric Check, duplicate addresses, routes and configurations that the **Timeline** page shows, and its critical log lines. What a healthy fabric does all day is in the timeline only while there is room for every event: ECN marks and pause frames without a discard, optical or BER health between excellent and good. It is no reason for a new report.
- Optical events in the timeline: a change of a port's optical health is reported. A link-margin drop of 3 dB or more is reported between two consecutive samples that grade the same Rx lanes, an Rx-power drop when they also name the same worst lane. When the graded lanes change (a breakout plan change, an upgrade that assigns lanes differently) the comparison starts again and the change alone creates no event. Two samples that do not both list their lanes (history written by an earlier version) are compared unless they name different worst lanes.
- Optical correlation: sub-ports of one breakout cage whose warning or critical state the module's temperature or voltage alone caused are one optical entry (`...; one module in swp3, sub-ports swp3s0, swp3s1, swp3s2, swp3s3`); sub-ports whose link is down stay separate entries. A module whose link is down, because its server is off or the port is shut, is an incident only when the module itself has a fault.
- Optional critical/error/warning logs can be attached to the request.
- Persistent site facts can be saved in **Memory**, including with `remember: ...` or `hatırla: ...`; a fact can be removed with `forget: <fragment>`.
- Chats can be exported for later review.
- Supported providers include Ollama, Gemini, OpenAI, Claude/Anthropic, NVIDIA inference, and custom OpenAI-compatible endpoints. Provider settings include endpoint URL, API key, model, optional search model, and proxy. **List** beside the model shows what Ollama, OpenAI, Claude or Gemini offers today, asked with the key in the form. Until a provider is set up the page says `No AI provider is set up yet` and sends no question.

> **Data handling:** When a cloud or custom provider is selected, the user
> question, bounded conversation history, relevant persistent Memory facts,
> supplied fabric context, and live-check results are sent to the configured
> endpoint. This can create privacy, data-egress, and usage-cost implications.
> Optional web search is used only when a search model is configured and the
> request calls for web research.
>
> Credential-like values in everything sent to such an endpoint are replaced
> by `***REDACTED***`. With the local Ollama provider the chat context is not
> masked, because it stays on the host. The input of the autonomous analysis
> and of **Analyze**, and the report that is saved and returned, are masked
> for every provider, Ollama included: that report is published without login
> at `/ai/export_json`. Masking is pattern-based and not a guarantee.

The autonomous analyzer is triggered after a successful full collection and
throttled to at most once per hour; it runs only when an AI provider and model
are configured. A hosted provider (OpenAI, Claude, Gemini, NVIDIA) also needs a
saved API key: without one no request is sent, and the Ask-AI page names the
reason. While nothing changes, the last report is kept for up to six hours
without a request to the provider, and the page marks it as reused. A change is
a device that answers or stops answering, a running configuration, a new event
of the 24-hour timeline, or a problem that comes or goes in Hardware, Cable
Check, Fabric Check, Duplicate IP/MAC, EVPN Multihoming, MLAG, Routes or the
critical log messages, a port that its switch has shut, or a BGP update storm.
The analysis is tiered: a cheap findings-only scan gates the full synthesis
call (skipped entirely when complete coverage is clean), and critical findings
trigger a targeted per-device drill-down. The scan stage uses
`AI_FALLBACK_MODEL` automatically when configured; single-model setups use the
same `AI_MODEL` for the scan — savings come from skipping calls, not from
requiring a second model. AI memory, analyses, and snapshots are stored under
`/var/lib/nfa/ai`; Docker deployments should persist the `nfa-ai-state` volume.

The active P2P design selected on the admin **Inventory** page is also
used to enrich autonomous incident candidates with intended physical
location and expected peer/cable/transceiver data. Of the active IPAM design
the analysis is told the file and the number of its records; Ask-AI looks
addresses, names and BGP data up in it (`[IPAM: ...]`, see above).
A transactionally current report can be saved when some devices are
explicitly unavailable; those devices stay `UNKNOWN`. A switch that does not
answer, because it is off or was taken out, does not make the scan incomplete:
when nothing else is missing, and more than half of the switches answered, the
others are judged as in any scan, the report is compared with the one before, and the
line of the confidence names the silent ones, `No answer from leaf-38: what it does is
unknown`. A finding about such a switch is not called resolved. When a part of
another switch could not be read, the scan is incomplete, and the comparison
waits for the next complete one.

In **Ask-AI → Settings**, select **Nvidia (inference)** to choose a primary
and fallback model. GPT-6.2 Astra is the default primary and Claude Opus 5.5
is the default fallback. Both menus offer the same seven models in this order.

| Model | Gateway model ID | Highest reasoning effort | Gateway context (tokens) |
|-------|------------------|--------------------------|--------------------------|
| GPT-6.2 Astra | `openai/openai/gpt-6.2-astra` | `xhigh` | 922,000 |
| GPT-6.2 Sol | `openai/openai/gpt-6.2-sol` | `max` | 922,000 |
| Kimi K3.1 Pro | `nvidia/moonshotai/kimi-k3.1-pro` | `max` | 1,000,000 |
| DeepSeek V4.1 Flash 1017 | `nvidia/deepseek-ai/deepseek-v4.1-flash-1017` | `max` | 1,048,576 |
| Gemini 4 Argon | `gcp/google/gemini-4-argon` | `high` | 1,048,576 |
| Claude Sonnet 5.5 | `aws/anthropic/bedrock-claude-sonnet-5-5` | `max` | 1,000,000 |
| Claude Opus 5.5 | `aws/anthropic/bedrock-claude-opus-5-5` | `max` | 1,000,000 |

Ask-AI uses the selected model’s full gateway context window and reserves room
for the reply and token estimation. This applies to both primary and fallback
requests. A model that reasons before it answers gets 16,000 output tokens
more than its answer needs, because every provider counts reasoning as output
(with a custom endpoint or Ollama the limit stays that of the answer). Select
**None** to disable the fallback, or **Other model…** to enter a custom
gateway model ID. Custom routes can use the context settings below.

Additional AI settings are read from `/etc/nfa.conf` (the settings UI does
not expose them):

| Key | Purpose |
|-----|---------|
| `AI_CONTEXT_WINDOW_TOKENS` | Override the primary model’s assumed context (tokens) for routes outside the seven NVIDIA presets |
| `AI_FALLBACK_CONTEXT_WINDOW_TOKENS` | Equivalent override for the fallback model |
| `AI_SEARCH_URL` / `AI_SEARCH_KEY` | Separate endpoint and API key for the optional search model; unset, both are those of the main endpoint. Another endpoint needs its own key: without one the search stays off |

`AI_SEARCH_MODEL` and `AI_PROXY_URL` are also stored in `/etc/nfa.conf` and
correspond to the search model and proxy fields in the settings UI. The Gemini
provider sends its API key in the `x-goog-api-key` request header, not in the
URL; a proxy that filters request headers has to let that header through.
**Test Connection** rejects an API key that contains a line break or a
character that cannot be sent in an HTTP header, before it contacts the
provider: paste the key as a single line.
`AI_ANALYSIS_MIN_INTERVAL_SECONDS=3600` is an environment-only override for
the post-pipeline autonomous attempt throttle.

Local/air-gapped deployments can use the Ollama provider fully offline: run a
current tool-capable local model and ensure its context length is large enough
for the supplied fabric context (compact prompts are used automatically for
local models).

## [02g] switch lifecycle and Analysis Scope

Admins and operators can open **Analysis Scope** below their name in the
sidebar. Combine a fabric, a compute plane, a part of the switch name and a
handover status. For example, **Compute (EW) → EW-P2 → Commissioning** shows only
switches in the second compute plane that are still being commissioned.

* **Fabric** lists the groups in the current inventory, including NS, OOB
  and Border where present. NFA reads switch roles first, then checks topology
  groups and recognizable hostname prefixes. Unresolved switches remain
  available under **Unclassified**.
* **Compute plane** appears once **Compute (EW)** is chosen and has known planes.
  **All planes** includes switches without a plane assignment. Switching
  fabrics clears the plane selection.
* **Switch name** takes any part of a hostname or of a display name, in upper or lower case, for a pod or
  a row that only the names show: `ew-p1-leaf-6` finds `ew-p1-leaf-6` and
  `ew-p1-leaf-60` to `ew-p1-leaf-69`.
* **Handover status** shows counts within the chosen fabric, plane and name.
  **All statuses** includes **Commissioning** and **Handed Over**.
  Zero matches give an empty report.

The preview shows matching switches against the full inventory. **Apply
scope** saves the selection for this browser tab. **Cancel** discards changes.
Choose **Reset filters** then **Apply scope** to return to all switches.
Admins can follow **Manage Handover** to open **Provision → Handover**
with the preview filters. Following the link leaves the applied scope,
device selections and lifecycle states unchanged.

Scope filtering applies to LLDP Results and Matrix, BMC results, BGP,
Duplicate, Link Flap, Optical, BER, PFC/ECN, EVPN-MH, MLAG, Hardware, Logs,
Assets, Transceiver, Predictive, Timeline, Routes, Config-Drift, Fabric-Check
and LLDP Problems views. LLDP uses the switch reporting
each port. A neighbor can appear in that record even when the neighbor
is outside the scope. Fabric, the topology maps, Archive and the passwordless
Cable Check view remain global, and so do their files. Collection still runs
across the fabric.
Fabric-Check shows a link when one of its ends is in the scope. It names only
what it found, so the links and switches it looked at have no scoped count, and
the MTU distribution is hidden.
On the Transceiver view the scoped **Total Modules** figure counts each
physical module once and the port figure beside it counts the visible rows.
On the BER view the scoped **Not Graded** figure counts the ports of the
selected switches, and so do the two numbers under it (awaiting sample, idle).

Changing Analysis Scope never redirects to a separate lifecycle dashboard.
If a supported report is open, that report reloads in place so its rows,
summaries, selectors, and CSV export are recalculated. On Fabric, the selected
scope remains stored for later reports, but the dashboard stays unfiltered.
The former Commissioning/Handed Over monitoring overview has been retired;
**Provision → Handover** remains the admin-only workspace for viewing and
changing lifecycle classification.

Scoped CSV exports contain only matching records. Global top-N anomaly
samples are hidden in scoped mode when a reliable scoped count cannot be
derived. If the selected scope cannot be verified, the report shows an error.

## [02h] interactive Console (admin only)

The Console provides simultaneous interactive sessions to inventory devices
and the NFA host. It supports multiple tabs, session reattachment within the
browser session, search, copy buffer, session-log download, and sending
selected output to Ask-AI. A device can be opened directly with
`/console.html?target=<hostname>`.

> **Broadcast warning:** Broadcast sends the entered text and Enter
> immediately to every connected session, without a confirmation dialog. An
> empty value is rejected with a warning and nothing is sent. Disconnected
> sessions are skipped and reported.

> **Privilege warning:** Console is an unrestricted interactive shell, not the
> allowlisted Device Details command runner. Input is forwarded directly to a
> login shell or switch SSH PTY and can change the NFA host or a device with
> the connected account's privileges.

The Console does not connect to a switch whose host key has changed, as after
its system was installed again. NFA removes the old key when it has upgraded
the switch itself or deployed the first Base Config to it. In all other cases,
check that it is your switch and remove it with the account of NFA:
`ssh-keygen -R <address>`.

## [02i] fleet Commands (admin only)

The **Commands** page (`/commands.html`) runs one reviewed, allowlisted
diagnostic command across one or more selected inventory devices. Targets are
grouped by role and support search, per-group selection and select-all.
Command presets mirror Device Details (system, interfaces, L2, routing,
EVPN/VXLAN, EVPN-MH, config and logs); a custom command can also be entered.

Runs use a bounded three-device client pool, per-device output cards, Stop,
and short retries when another command owns a device lock. Three at a time
leave most of the twelve default CGI workers to the rest of the UI. Ask-AI can
prefill the targets and command through **Run in Commands**, but it never
auto-executes: the administrator must review and click **Run**.

## [02j] machine-readable exports (public API)

NFA publishes a versioned, machine-first view of every current analysis
domain, plus LLDP wiring, transceiver inventory and the latest Ask-AI report.
These endpoints are designed for `curl`, `jq`, scripts and external monitoring
systems; no browser session is required.

> **Public-data boundary:** every endpoint in this section is deliberately
> unauthenticated. Exports can contain device names, neighbors, addresses,
> interfaces, serial numbers, log messages and AI-generated operational
> analysis. Restrict the NFA web service with network ACLs/TLS, or
> [close the exports](#close-the-exports) if this disclosure is not acceptable.
> No CORS headers are added, so cross-origin browser JavaScript is
> not enabled by default.

The exports of this section are public. Everything under `/configs/`,
`/hstr/`, `/downloads/` and `/monitor-results/` needs a login (see
[authentication](#10-authentication)); that includes the files behind these
exports when they are requested by their directory path, such as
`/monitor-results/export/<domain>.json`. Other content is served without a
login too: the login page with the scripts, styles and images of the UI,
`/lldp_results.ini` and `/problems-lldp_results.ini` (LLDP neighbor data),
`/topology.dot`, `/topology_config.yaml`, `/display-aliases.json`,
`/topology/topology.js` (the devices and cables of the
[topology maps](#02q-topology-maps), with management addresses, models and
serial numbers), and what ONIE and ZTP fetch (`/cumulus-ztp.sh`, the OS images with their
`onie-installer` aliases, `/serial-mapping.txt`, `/generated_config_folder/`
with the complete NVUE start-up configuration of each device,
`/provision-uploads/`).

### Close the exports

Clear **Offer the exports without a sign-in** under **Setup → Run NFA → Exports**
and save (or set `PUBLIC_EXPORTS=false` in `/etc/nfa.conf`). It counts from the next
request on. All endpoints of this section, the two files with LLDP neighbor data and
the four with the topology that are named above then need the session of an account
and answer HTTP 401 without one. A script signs in once and keeps the cookie, as for
the [login-protected paths](#login-protected-paths).

- Monitoring systems and scripts that read these addresses without a session get
  nothing any more. NetAgent reads the files on the server and goes on.
- What ONIE and ZTP fetch stays open: a new switch cannot sign in.
- [Cable Check](#cable-check) goes on showing its five views, and to its session, which
  everybody gets without a password, the files they read stay open: `/lldp_results.ini`,
  `/problems-lldp_results.ini`, `/display-aliases.json`, `/topology/topology.js` with the
  management addresses, models and serial numbers of the switches, `/ber/export_json` and
  `/flap/export_json`. To close these as well, switch Cable Check off.

The switch is on after an installation, is kept by an update and travels in a backup.

### Discover available exports

Start with the index rather than hardcoding availability:

```bash
base=http://<host>

# Complete discovery document
curl -fsS "$base/export_json" | jq .

# Pipeline freshness
curl -fsS "$base/export_json" | jq '.monitor'

# Available reports and their URLs
curl -fsS "$base/export_json" |
  jq '.reports[] | select(.available) |
      {report, updated, row_count, export_json, export_csv}'

# Compact TSV inventory for shell automation
curl -fsS "$base/export_json" |
  jq -r '.reports[] |
         [.report, .available, (.updated // "N/A"),
          (.row_count // "N/A"), .export_json, (.export_csv // "N/A")] | @tsv'
```

The index payload is:

| Field | Meaning |
|---|---|
| `success` | `true` when the discovery document was generated |
| `schema_version` | Index schema version (currently `1`) |
| `service` | `nfa-export` |
| `generated_at` | UTC ISO-8601 time when the index request was served |
| `monitor.status` | Current monitor manifest status |
| `monitor.completed_at` | Time of the last published full monitor generation |
| `monitor.pipeline_complete` | Whether that generation completed its full publish contract |
| `monitor.max_age_seconds` | Freshness window recorded by the monitor manifest |
| `monitor.analyses` / `monitor.skipped` | Analysis domains included or deliberately skipped |
| `monitor.stale` | `true` when a stale marker exists or the manifest exceeded its freshness window |
| `reports[]` | One discovery record per LLDP, monitor domain, transceiver and AI export |
| `reports[].available` | Whether that endpoint currently has a published artifact |
| `reports[].updated` | Report-generation time, UTC ISO-8601 when known |
| `reports[].collection_status` | Domain collection status when the common export supplies it |
| `reports[].counts` | Domain-specific headline counts; not for LLDP and AI |
| `reports[].row_count` | Number of exported table rows; not for LLDP and AI |

An unavailable report remains in the index with `available: false`. Static
monitor/transceiver URLs return nginx `404` until their first successful
publish, and while their analysis is switched off; use the index when that state is expected.

### Endpoint matrix

| Endpoint | Format | Production model | Notes |
|---|---|---|---|
| `/export_json` | JSON | Generated on request | Discovery/freshness index; no CSV form |
| `/lldp_results/export_json` | JSON | Generated on request from published `lldp_results.ini` | Counts and classified wiring rows |
| `/lldp_results/export_csv` | CSV | Generated on request | The rows of the LLDP page's default problems-first Download CSV, except that the P2P design columns of a three-part breakout port can name another design line (see [03a]); optional `?p2p=1` renders the display-alias labels |
| `/bgp/export_json`, `/bgp/export_csv` | JSON / CSV | Atomic monitor artifact | BGP rows; JSON `extra.evpn` contains the EVPN VNI/route summary, with the VNIs that reach no other switch in `isolated_vnis`, one or more entries for each switch |
| `/evpn-mh/export_json`, `/evpn-mh/export_csv` | JSON / CSV | Atomic monitor artifact | Ethernet Segment/PE/LACP/DF findings |
| `/duplicate/export_json`, `/duplicate/export_csv` | JSON / CSV | Atomic monitor artifact | IP, MAC and APIPA findings |
| `/flap/export_json`, `/flap/export_csv` | JSON / CSV | Atomic monitor artifact | Per-port carrier-transition windows |
| `/optical/export_json`, `/optical/export_csv` | JSON / CSV | Atomic monitor artifact | Per-port DOM/health/lane data |
| `/ber/export_json`, `/ber/export_csv` | JSON / CSV | Atomic monitor artifact | BER, share of errored frames and counter deltas |
| `/pfc-ecn/export_json`, `/pfc-ecn/export_csv` | JSON / CSV | Atomic monitor artifact | Per-port traffic signal/delta/rate data |
| `/hardware/export_json`, `/hardware/export_csv` | JSON / CSV | Atomic monitor artifact | Per-device platform health |
| `/log/export_json`, `/log/export_csv` | JSON / CSV | Atomic monitor artifact | Current normalized log findings; `repeats` is how many more lines like a row, differing only in their numbers, its section's window held; what may be a secret, and the name of an unknown user at a login, read `[hidden]` |
| `/config-drift/export_json`, `/config-drift/export_csv` | JSON / CSV | Atomic monitor artifact | Recent config drift events (detected time, +/- line counts, the first change, a value before and after it, without that of a secret) |
| `/routes/export_json`, `/routes/export_csv` | JSON / CSV | Atomic monitor artifact | Per device/VRF route-table metrics and anomaly notes |
| `/fabric-check/export_json`, `/fabric-check/export_csv` | JSON / CSV | Atomic monitor artifact | MTU/speed/config consistency findings per link/port, ports without a VLAN of their configuration, switches in maintenance mode, and what a switch does otherwise than its own configuration says |
| `/transceiver/export_json`, `/transceiver/export_csv` | JSON / CSV | Atomic transceiver-scan artifact | Firmware/vendor/part/serial inventory, one row per port (module totals in `counts`) |
| `/predictive/export_json` | JSON only | Atomic predictive-analysis artifact | Actionable predictive-health rows (severity, risk score, horizon, device, port or sensor, family, top risk signals, recommended action) with totals in `counts` |
| `/ai/export_json` | JSON only | Verbatim current `analysis.json` | Latest autonomous/manual persisted report; `analysis` is Markdown and must be checked for a non-empty value |

There is no separate public EVPN-summary endpoint: it is carried in the BGP
JSON export under `extra.evpn`. Assets, raw configs, topology source files,
packet captures and historical AI conversations are not part of this public
export contract.

### LLDP results JSON example

`/lldp_results/export_json` is rendered from the same published
`lldp_results.ini` consumed by the LLDP page. Rows use the page's default
problems-first order (`FAILED`, `WARNING`, `NO INFO`, `SUCCESS`):

```json
{
  "schema_version": 1,
  "domain": "lldp_results",
  "generated_at": 1784198403,
  "collection_status": null,
  "counts": {
    "successful": 1,
    "failed": 1,
    "warnings": 1,
    "no_info": 1,
    "total": 4
  },
  "columns": [
    "local_device",
    "local_port",
    "port_status",
    "expected_device",
    "expected_port",
    "actual_device",
    "actual_port",
    "lldp_status",
    "status",
    "connection_health"
  ],
  "rows": [
    {
      "local_device": "leaf-01",
      "local_port": "swp4",
      "port_status": "DOWN",
      "expected_device": "spine-01",
      "expected_port": "swp13",
      "actual_device": null,
      "actual_port": null,
      "lldp_status": "Fail",
      "status": "FAILED",
      "connection_health": "Local Port is DOWN"
    },
    {
      "local_device": "leaf-01",
      "local_port": "swp2",
      "port_status": "UP",
      "expected_device": "spine-01",
      "expected_port": "swp11",
      "actual_device": null,
      "actual_port": null,
      "lldp_status": "No-Info",
      "status": "NO INFO",
      "connection_health": "No LLDP Response Received"
    },
    {
      "local_device": "leaf-01",
      "local_port": "swp6",
      "port_status": "UP",
      "expected_device": "spine-01",
      "expected_port": "swp16",
      "actual_device": "spine-02",
      "actual_port": "swp16",
      "lldp_status": "Fail",
      "status": "WARNING",
      "connection_health": "Wrong Device: Expected spine-01, Got spine-02"
    },
    {
      "local_device": "leaf-01",
      "local_port": "swp1",
      "port_status": "UP",
      "expected_device": "spine-01",
      "expected_port": "swp10",
      "actual_device": "spine-01",
      "actual_port": "swp10",
      "lldp_status": "Pass",
      "status": "SUCCESS",
      "connection_health": "LLDP Connection Verified"
    }
  ],
  "created": "2026-07-16 10-40-03"
}
```

`created` is the original timezone-less local `Created on ...` value retained
for page compatibility; `generated_at` is that value interpreted in the NFA
process timezone and converted to Unix epoch (the example assumes UTC).
Missing expected/actual values are `null` in JSON and render as `N/A` in CSV.

### Common monitor-domain JSON contract

Monitor domains and the transceiver export use schema version `1`:

```json
{
  "schema_version": 1,
  "domain": "ber",
  "generated_at": 1784188800,
  "collection_status": "complete",
  "counts": {"total_ports": 128, "critical": 2},
  "columns": ["device", "interface", "status"],
  "rows": [
    {"device": "leaf-01", "interface": "swp1", "status": "CRITICAL"}
  ]
}
```

- `generated_at` is a Unix epoch integer; the discovery index exposes
  human-friendly UTC ISO timestamps.
- `collection_status` is `current` when every switch was read (BER and Optical write
  `complete`; for PFC/ECN every switch that Assets reached), else `partial` or `unavailable`,
  and for Routes `stale` when the Fabric Scan has stopped. Missing evidence never becomes a
  healthy zero.
- The predictive export has a shape of its own: `generated_at` is UTC ISO-8601 (the epoch is in
  `generated_epoch`), `collection_status` is `ok` or `empty`, and rows hold lists and objects.
- `counts` is domain-specific and matches the report's summary contract.
- `columns` is the canonical ordered registry for that domain and exactly
  matches CSV column order.
- `rows` contains flat JSON-safe scalar values. Missing values are `null`
  (in the BGP export `—` in `down_since` and `N/A` in `interface` and `description`, as on
  its page); non-finite numbers become `null`; list/set values are space-joined.
- Status-like values keep each report's native vocabulary and casing:
  uppercase for BGP `state`/`health`, BER `status`, duplicate `severity`,
  hardware `health` and LLDP `status`; lowercase for optical `health` and
  EVPN-MH/flap/PFC-ECN `status`. Match the exact strings shown by a live
  export when writing filters.
- `extra` is optional and omitted when empty. It currently carries the EVPN
  summary for BGP.
- `schema_version` governs compatibility. Columns are only added within a schema version, as a
  rule at the end (`loss_minimum` of PFC/ECN came into the middle): read fields by name, CSV
  columns by their header.

For BGP, `extra.evpn` contains `domain`, `generated_at`,
`collection_status`, `coverage_expected`, `coverage_current`, `total_vnis`,
`l2_vnis`, `l3_vnis`, `type2_routes`, `type5_routes`, `route_coverage`, `isolated_switches`
and `isolated_vnis`.

Unknown row keys are rejected during analysis publication. A schema mismatch
therefore fails/rolls back the analyzer transaction rather than silently
changing the public API.

### AI JSON special contract

`/ai/export_json` is intentionally a verbatim view of the latest private
`analysis.json`, not the flat monitor-domain schema. Its stable primary
consumer field is:

```bash
curl -fsS http://<host>/ai/export_json |
  jq -er '.analysis | select(type == "string" and length > 0)'
```

The object can additionally contain `timestamp`, `generated_at`,
`device_count`, `provider`, `model`, `fallback_used`, `changes`, `collection`,
`timeline`, `evidence`, `confidence`, `findings`, `findings_summary`,
`baseline`, `reused`, `stages`, `design_source`, and
`audit_verifications`. Optional fields depend on whether the report was
reused, whether collection coverage was complete, and which design/audit
enrichment was available. Consumers should tolerate absent additive fields.
There is no AI CSV endpoint.

`analysis.json` is written masked for every provider, the local Ollama
provider included. The value that follows a keyword such as `password`,
`secret`, `community` (also `readonly-community-v6` and the `snmpd.conf`
`rocommunity`/`rwcommunity` forms), `key-string`, `psk`, `md5`,
`auth-md5`/`auth-sha*`, `encrypt-aes*`/`encrypt-des`, `authentication-key`,
`cak`, `token` or `api-key`, and the keys of an `snmpd.conf` `createUser`
line, appear as `***REDACTED***`. Expect that marker inside `.analysis`, also
after such a word in plain prose where no secret followed. Such a keyword
also counts as the last part of a name joined with `_` (`ansible_password`,
`tacacs_secret`, `snmp_community`), and so do `..._pass` and the NVUE
`md5-key`. After `_`, `community` is masked only in SNMP names, so
`bgp_community` keeps its value, and `..._md5` is taken for a checksum and
left as it is. In JSON the string value of such a key is masked
(`"password": "..."`), and so are the SNMP community names and SNMPv3 keys
that `nv ... -o json` prints as the names below `readonly-community`,
`auth-sha` or `encrypt-aes`; other objects, lists and numbers are not. The
masking is pattern-based and not a guarantee, so the public-data boundary
above applies unchanged.

### Ordered row columns

The complete version-1 registry is:

- **BGP:** `device`, `neighbor`, `neighbor_ip`, `vrf`, `address_family`,
  `interface`, `state`, `health`, `asn`, `uptime`, `down_since`,
  `prefixes_received`, `prefixes_sent`, `messages_received`, `messages_sent`,
  `in_queue`, `out_queue`, `table_version`, `version`, `description`,
  `prefixes_before` (set while a session brings no prefix any more)
- **EVPN-MH:** `esi`, `status`, `reason`, `device_a`, `bond_a`, `df_a`,
  `lacp_a`, `device_b`, `bond_b`, `df_b`, `lacp_b`, `vnis`, `orphan`,
  `inconsistent`, `bypass_active`
- **Duplicate:** `finding_type`, `severity`, `kind`, `vlan`, `vni`, `address`,
  `macs`, `hosts`, `local_ports`, `vteps`, `sequence`, `delta`, `events`,
  `stale`, `count`, `note`, `mac_count`, `historical_macs`, `historical_mac_count` (MACs that
  had the address earlier), `stale_binding_macs`, `stale_binding_mac_count` (MACs with only a
  `STALE` neighbor entry for it). For MAC rows `kind` is `confirmed`, `dad`,
  `mobility`, `fdb-observed` (seen on several switches, edge ports not
  verified) or `context`. The export `counts` object and
  `summary/duplicate-summary.json` carry `mac_fdb_observed_total` next to
  `confirmed_mac_total`
- **Flap:** `device`, `interface`, `status`, `flaps_30s`, `flaps_1m`,
  `flaps_5m`, `flaps_1h`, `flaps_12h`, `flaps_24h`, `total_transitions`.
  One row per physical port and per bond (MLAG peer links are bonds) the
  switch lists, so there are more rows than in the BER and PFC/ECN reports. A
  bond can go down while its members keep their carrier. A window that is
  shorter than the time between two collections cannot be measured: it is 0
  here and a dash on the page. A port whose counter could not be read keeps its
  row with the status of what was counted before, `ok` as a rule, and so does a
  port that the latest complete carrier collection did not list, until a second
  one confirms that it is gone. VLAN
  sub-interfaces have no row, and `total_ports` and `stability_percent` in
  `counts` are computed over these rows only, the second without `unread_ports`,
  the ports of switches that did not answer
- **Optical:** `device`, `interface`, `health`, `rx_power_dbm`,
  `tx_power_dbm`, `temperature_c`, `link_margin_db`, `voltage_v`,
  `bias_current_ma`, `rx_lanes`, `tx_lanes`, `bias_lanes`, `anomalies`,
  `inactive_lanes` (channels the module exposes but does not light: no
  optical power and no laser bias current, so they are not graded),
  `rx_lane_ids`, `tx_lane_ids`, `bias_lane_ids`, `rx_power_lane`,
  `tx_power_lane`, `bias_current_lane`. The `*_lane_ids` columns give the
  module channel of each value in `rx_lanes`, `tx_lanes` and `bias_lanes`, in
  the same order and blank-separated. For a breakout sub-port (`swpNsM`) the
  lane fields cover only the channels that sub-port owns, so its ids need
  not start at 1 (for example `5 6 7 8`).
  `rx_power_lane`, `tx_power_lane` and `bias_current_lane` name the channel
  of the headline `rx_power_dbm`, `tx_power_dbm` and `bias_current_ma`
  values. A power side the module does not monitor has an empty lane list
  and a null headline value. `link_margin_db` is the lowest graded lane's RX
  power above the module's own RX low alarm when the module prints a valid
  RX power threshold table, otherwise above the generic -14 dBm sensitivity.
  `anomalies` holds one `SEVERITY: message` item per finding, joined with
  `; `; a semicolon inside a message is written as a comma, so the cell
  splits into its items on `;`. `counts` carries per-module figures next to
  the per-port ones: `critical_findings`, `warning_findings` and
  `unplugged_modules` (see [Optical port states](#optical-port-states))
- **BER:** `device`, `interface`, `neighbor_device`, `neighbor_port`, `status`,
  `sample_status`, `raw_ber`, `effective_ber`,
  `frame_error_density`, `symbol_errors`, `symbol_error_delta`,
  `delta_packets`, `delta_rx_errors`, `delta_tx_errors`, `delta_rx_dropped`,
  `delta_tx_dropped`, `sample_window`, `severity_reasons`,
  `frame_error_share`, `graded_at`.
  `frame_error_share` is the share of errored frames in the worse direction
  (`0.005` is 1 in 200) and is what the port is graded by;
  `frame_error_density` is the same count per bit. `graded_at` is the time of
  the earlier sample when `status` comes from that and not from the current
  one. `sample_status` is `analyzed`, `baseline`,
  `counter_reset`, `insufficient_traffic` or `idle` (no new packets, errors
  or drops since the previous collection: an unused or down port; its
  `status` stays `UNKNOWN`). The BER `counts` object carries `unknown` (all
  ungraded ports) and `idle` (the idle subset of `unknown`);
  `summary/ber-summary.json` carries the same two keys
- **PFC/ECN:** `device`, `interface`, `status`, `signal`,
  `ecn_marked_delta`, `ecn_marked_rate`, `rx_pause_delta`, `rx_pause_rate`,
  `tx_pause_delta`, `tx_pause_rate`, `loss_delta`, `loss_minimum` (at least so many
  frames were discarded, also where `loss_delta` is `null`), `sample_status`,
  `timestamp`, `sample_duration_seconds`, `ecn_share_percent`.
  The timestamp records when the port was read. The report's `generated_at`
  can be later, especially on a large fabric.
- **Hardware:** `device`, `model`, `health`, `cpu_temp_c`, `asic_temp_c`,
  `memory_pct`, `load_raw`, `load_per_core`, `cores`, `psu_efficiency`,
  `psu_in_w`, `psu_out_w`, `fans`, `psu_status`, `psu_status_complete`,
  `psu_status_detail`, `psus`, `psu_redundancy`, `power_leds`, `fan_status`,
  `fan_status_complete`, `fan_status_detail`, `fan_states`, `sensor_alarms`,
  `disk_pct`, `clock`, `services` (`All services run`, or the names of those that do not)
- **Log:** `device`, `severity`, `age`, `timestamp`, `section`,
  `message`, `repeats`. Each retained row represents one occurrence plus
  `repeats` additional occurrences omitted from the sample. Overlapping
  journal sections count a shared occurrence once.
- **Config drift:** `detected_at`, `device`, `change_type`, `lines_added`, `lines_removed`,
  `collected_at`, `summary`
- **Routes:** `device`, `vrf`, `status`, `routes_total`, `routes_delta`, `bgp_routes`,
  `kernel_routes`, `static_routes`, `other_routes`, `ecmp_routes`, `max_ecmp_width`,
  `arp_entries`, `note`
- **Fabric check:** `check`, `severity`, `device_a`, `port_a`, `value_a`, `device_b`,
  `port_b`, `value_b`, `detail`
- **Transceiver:** `device`, `port`, `identifier`, `vendor`, `part_number`,
  `serial`, `vendor_rev`, `connector`, `fw_version`, `cable_byte130`,
  `fw_status`, `fw_status_detail`, `module` (the physical module the port
  row belongs to: `<device>/<cage>`, plus `/<serial>` when a serial is
  printed; the sub-ports of a breakout cage share the value, so rows can be
  counted per module). Rows are per port: a module in a breakout cage
  appears once per sub-port with the same `serial`. `counts.total_modules`,
  `counts.fw_versions` and `counts.status_counts` count each physical module
  once (device + cage `swpN`, plus the serial when printed);
  `counts.total_ports` equals `row_count`. Do not derive the module total
  from `row_count`. `medium` is what the module is (`copper cable`, `active copper
  cable`, `active optical cable`, `active cable` where nothing tells which of the two,
  `optical module`, `RJ45 module`), `length_m` the length of a cable
- **LLDP results:** `local_device`, `local_port`, `port_status`,
  `expected_device`, `expected_port`, `actual_device`, `actual_port`,
  `lldp_status`, `status`, `connection_health`

### CSV contract

- CSV rows and order match the corresponding JSON `rows` and `columns`, except in the LLDP CSV:
  it has the columns of the page, without `lldp_status`, with rack, U position and P2P line.
- LLDP CSV uses the UI's display headers and default order:
  `FAILED`, `WARNING`, `NO INFO`, then `SUCCESS`.
- Missing/empty/`none`/`n/a` values render as `N/A`; in the rack, U position and P2P columns
  of the LLDP CSV they stay empty.
- Fields use RFC-4180 quoting, CRLF line endings and a trailing CRLF.
- Text values beginning (after trimming) with `=`, `+`, `-`, or `@` are
  prefixed with `'` to prevent spreadsheet-formula execution. Numeric cells
  are never guarded, so negative telemetry (optical dBm, counter deltas)
  stays machine-parseable. The only text cells exempt are the optical lane
  lists (`rx_lanes`, `tx_lanes`, `bias_lanes`, `inactive_lanes`,
  `rx_lane_ids`, `tx_lane_ids`, `bias_lane_ids`), and only while such a cell
  holds nothing but digits, signs, dots and blanks (for example
  `-1.2 -0.9 -1.5`); any other text that merely looks numeric keeps the
  guard, as on the LLDP page.
- Monitor CSV downloads use `nfa_<domain>_export.csv`; transceiver uses
  `nfa_transceiver_export.csv`; LLDP uses
  `LLDP_Report_<report-created>.csv`, or
  `LLDP_Report_P2P_<report-created>.csv` for `?p2p=1`.
- These addresses always have commas and decimal points. A **Download CSV**
  button of a page makes a file for a spreadsheet: it starts with a UTF-8 mark,
  and in a browser whose language writes a decimal comma (Turkish, German,
  French) it has semicolons and decimal commas, so that Excel opens it in
  columns.

```bash
base=http://<host>

# Save using the server-provided filename. With -J curl never overwrites: a second run in the
# same folder ends with (23) and leaves the old file
curl -fSJO "$base/ber/export_csv"
curl -fSJO "$base/lldp_results/export_csv"

# Or choose the filename explicitly
curl -fsS "$base/pfc-ecn/export_csv" -o pfc-ecn.csv
```

### LLDP display-alias labels (`?p2p=1`)

The LLDP page's `P2P` toggle swaps device and port names for the field labels
configured in Setup, and its Download CSV follows the toggle. The headless CSV
reproduces both renderings:

| Request | Local/Expected/Active device and port columns |
|---|---|
| `/lldp_results/export_csv` | The names the report itself carries (page toggle OFF) |
| `/lldp_results/export_csv?p2p=1` | The configured field labels (page toggle ON) |

```bash
# Cabling-team view: field labels where one is configured
curl -fSJO "http://<host>/lldp_results/export_csv?p2p=1"
```

`p2p=1` is the only accepted spelling; any other value or key is ignored and
serves the canonical rendering. Only the six device/port columns change —
header row, column count, row order, `Port Status`, `Status`,
`Connection Health`, the `P2P Sheet`/`P2P Line`/`P2P SEQ` design columns and the
six Rack / U-Pos location columns are
identical in both modes, and a name with no configured label keeps the name the
report carries. With no labels configured, the two renderings are byte-equal.
`/lldp_results/export_json` has no alias mode: it is the canonical machine view.

### Querying and automation examples

Exports are full current snapshots. Apart from the LLDP CSV's `p2p=1` rendering
switch above, there are no server-side query parameters for filtering,
pagination, lifecycle scope, time range, or format selection; JSON vs CSV is
selected by the path. Apply filters client-side:

```bash
base=http://<host>

# Refuse automation when the full monitor generation is stale
curl -fsS "$base/export_json" |
  jq -e '.monitor.pipeline_complete == true and .monitor.stale == false'

# All non-established/down BGP rows (state/health are uppercase in BGP rows)
curl -fsS "$base/bgp/export_json" |
  jq '.rows[] | select((.state // "") != "ESTABLISHED")'

# Critical/warning EVPN-MH segments
curl -fsS "$base/evpn-mh/export_json" |
  jq '.rows[] | select(.status == "critical" or .status == "warning")'

# Active/non-aged duplicate findings
curl -fsS "$base/duplicate/export_json" |
  jq '.rows[] | select(.stale != true and
      (.severity == "CRITICAL" or .severity == "WARNING"))'

# Optical ports with unavailable/poor health
curl -fsS "$base/optical/export_json" |
  jq '.rows[] | select(.health == "critical" or .health == "warning" or
      .health == "unknown" or .health == "unplugged")'

# BER findings and their neighbor context (BER status grades are uppercase)
curl -fsS "$base/ber/export_json" |
  jq '.rows[] | select(.status == "CRITICAL" or .status == "WARNING") |
      {device, interface, neighbor_device, neighbor_port, status,
       raw_ber, effective_ber, severity_reasons}'

# LLDP rows needing attention
curl -fsS "$base/lldp_results/export_json" |
  jq '.rows[] | select(.status != "SUCCESS")'

# Latest AI report body (fails if the seeded state has no report yet)
curl -fsS "$base/ai/export_json" |
  jq -er '.analysis | select(type == "string" and length > 0)'

# Download every currently available CSV export, over the files of the last time
curl -fsS "$base/export_json" |
  jq -r '.reports[] | select(.available and .export_csv != null) |
         .export_csv' |
  while IFS= read -r path; do
    name=${path#/}
    curl -fsS "$base$path" -o "nfa_${name%/export_csv}_export.csv"
  done
```

Browser Analysis Scope and client-side table filters do not alter these
exports; they always describe the globally published current generation.

### Freshness, HTTP and atomicity

- All defined export routes, including dynamic JSON errors and nginx-generated
  `404` responses for not-yet-published static artifacts, use `Cache-Control:
  no-store, no-cache, must-revalidate, max-age=0`.
- Monitor-domain JSON/CSV pairs are generated from the same row objects as the
  HTML tables, validated as required pipeline artifacts, and published in the
  same rollback-safe monitor transaction.
- Transceiver JSON/CSV is produced with `transceiver_inventory.json` and copied
  to the web tree under the transceiver scan lock.
- LLDP JSON/CSV is generated on request from the exact published
  `lldp_results.ini`; it does not initiate collection.
- AI JSON streams the atomically replaced latest `analysis.json`; it does not
  run a new model request.
- LLDP and AI responses carry `X-NFA-Report-Created`. Static monitor-domain
  and transceiver responses expose freshness through JSON `generated_at` and
  the discovery index's `updated` value.
- JSON/CSV artifacts are mode `0664` and have SHA256 sidecars internally for
  pipeline validation. Sidecars are not public API endpoints.

| Condition | Result |
|---|---|
| Successful GET/HEAD | `200` with JSON or CSV |
| Unsupported method on dynamic index/LLDP/AI endpoints | `405` JSON error with `Allow: GET, HEAD` |
| Monitor/transceiver artifact not published yet | nginx `404`; index reports `available: false` |
| LLDP report not published yet, no AI analysis yet | `503` JSON error with `Retry-After: 60` |
| AI state file absent | `404` JSON error |
| Runtime configuration/export parser failure | `500` JSON error |

Use `curl -f`/`-fS` so non-2xx responses fail automation, and consult
`/export_json` before polling optional/skipped reports such as Optical. HEAD is
supported for discovery, LLDP and AI; static nginx exports also support normal
HTTP HEAD handling.

Fresh installations seed `analysis.json` with `{}`. Until the first persisted
analysis the index reports the AI report with `available: false`.

## [02k] BMC connections

**Wiring → BMC** compares expected BMC MAC addresses against the MAC
tables and physical link states collected from Cumulus/NVIDIA switches already
in `devices.yaml`. The table shows **Switch, Port, Expected-MAC, Active-MAC,
Hostname and Status** and follows the selected Analysis Scope.
The page uses the same header controls, searchable device selector, column
filter menus, sorting controls and table styling as **Results**.
**P2P: On/Off** uses the same display aliases and browser preference as Results.
Aliases apply to switch, port and hostname labels;
search accepts both real names and aliases. Result sorting and CSV follow the
displayed labels, while mapping edits and mapping CSV retain the real names.

Administrators can manage the same inventory from **Setup → BMC Mappings**,
**BMC → Edit Mappings**, or by double-clicking a result row. Add rows
individually or use **CSV Template / Import CSV** for bulk entry. Import previews
let you append or replace rows before **Save Mappings**. Concurrent changes
produce a conflict message without overwriting the other user's changes.

```csv
switch,port,expected_mac,hostname
oob-01,swp1,02:aa:bb:cc:dd:01,server-01-bmc
```

`switch`, `port`, `expected_mac` and `hostname` are required. The switch must
exist in inventory; physical ports such as `swp1` and `swp1s0` are supported.
A switch that gets another name in **Provision → Inventory** takes its rows along;
one that is renamed by hand in `devices.yaml` does not. The rows of a switch that is
not in the inventory stay and are not checked. The editor names such switches and can
remove their rows.
These are the editor's four fields. New mappings are monitored automatically;
no VLAN, IP address or enable switch is required. MAC addresses accept colon,
dash, dotted or compact notation and are saved in normalized colon notation.
This release does not probe BMCs or generate BMC alerts.

| Status | Meaning |
| --- | --- |
| MATCH | Expected MAC observed on the expected physical port. Extra MACs are shown as a warning. |
| MISMATCH | Another MAC is present on the expected port. |
| WRONG PORT | Expected MAC observed on another configured BMC port with current link/FDB data. |
| NOT SEEN | Port is up, but the expected MAC is absent. A silent BMC's MAC may have aged out; this does not establish that it is offline. |
| PORT DOWN | Current link data reports the expected port down. |
| UNKNOWN / STALE | Required observations are unavailable, failed or too old: 15 minutes, or two Fabric Scan intervals when Setup makes the interval longer. |
| DISABLED | Mapping is retained but excluded from comparison. |

FDB entries on virtual interfaces, bonds and known uplinks are not treated as
proof of a direct BMC connection. **Refresh** reads cached observations;
**Run BMC Check** starts the existing asynchronous fabric scan. Collection reuses
the switch's existing scan connection and retrieves link states in that same
session. An unrelated ARP/route collection failure does not discard valid BMC
observations. Hover over a status badge to see its diagnostic details,
observation time and last-seen time.

Mappings live in `bmc.yaml`, independently of observations. Native updates,
the persistent Docker config directory, and Setup backup/restore preserve
them. Exporting result CSV respects the current filters and Analysis Scope, and
its column `seen_at` says where the MAC of a `WRONG PORT` was seen;
exporting mapping CSV includes the editor's current rows.
Previously configured VLAN, BMC IP and enabled values remain supported and
are preserved when editing existing mappings. Legacy CSV files are accepted,
and so are files separated with semicolons; mapping exports include the
additional columns only when needed to preserve nondefault values.

## [02l] NetAgent (AI agent add-on)

NetAgent is the AI agent for the fabric: a program of its own, with its own
service and its own web UI (port 8787), that reads this NFA's inventory and
results. NFA does not contain it and runs without it. It is not Ask-AI:
[Ask-AI](#02f-ask-ai-admin-only) is part of NFA, NetAgent is installed beside
it.

- **Install, upgrade, remove:** **Setup → NetAgent** (step 12), from
  NetAgent's install archive `netagent.tar.gz`. The steps, and what an upgrade
  keeps, are under [NetAgent add-on](#netagent-add-on-step-12).
- **Open it:** the same step shows the installed version, the state of the
  service and, while it runs, the link to its web UI.
- **In Docker:** the container starts NetAgent itself. It needs a volume on
  `/home/nfa/netagent` and port 8787 published. The
  [three examples](DOCKER.md#three-examples) of the Docker guide end with a
  command that has both; [NetAgent](DOCKER.md#netagent) there says the rest.

## [02m] predictive health

**Analysis → Predictive** (`/predictive.html`) scores every physical port,
every RoCEv2 congestion port, every switch chassis and every thermal or fan
sensor from what the other analyzers have collected, and lists what is likely
to fail before those analyzers report it. It is computed on the NFA host with
the Python standard library alone; nothing leaves the host.

- **Two tiers:** physics and peer-group heuristics (optical decay slopes,
  laser bias rise, pre-FEC and post-FEC BER, RoCEv2 PFC/ECN/HOQ asymmetry,
  thermal, fan, PSU and control-plane anomalies), combined with a
  gradient-boosted tree model that is part of NFA (`predictive_model.json`).
- **Severity and horizon:** `CRITICAL` is a risk score of 70 or more with a
  24-hour horizon. `WARNING` is a score of 40 to 69 with a 48 to 72-hour
  horizon. What scores below 40 is not listed.
- **Flapping links:** a port that keeps flapping is a `WARNING` on its own,
  however often: a server that is being installed takes its port down and up
  all day. A link between two switches, one whose port NFA reads at both ends
  (by the design or by what LLDP heard), has no server behind it: it is a
  `WARNING` from five flaps in a day, where a port to a server is one from
  twenty, or from five in the last hour, and goes on to `CRITICAL` from about
  thirty flaps in a day or six in the last hour. Its signal says
  `between two switches`. The Flap report
  grades every port alike, so such a link can be listed here while it is OK
  there. The flaps of the last 24 hours are counted as the Flap report
  counts them: a collection interval that began before those 24 hours gives
  the part of its flaps that lies within them, the flaps taken as spread
  evenly over the interval. The last hour is counted the same way from
  intervals shorter than an hour, so a fabric collected every ten minutes
  reads the same last hour in both.
- **Pause frames:** a lossless fabric with traffic has them all day. One holds a port
  of 400 Gb/s for 84 microseconds at most, a hundred a second for one percent of the
  time. Up to 100 a second they do not count, and neither does their rise; above that
  only what is more counts. A discard counts at once.
- **Early precursors:** the `EARLY` badge marks a row that is `WARNING` or
  `CRITICAL` while the analyzers of that port or device (optical, BER, flap,
  fabric check, hardware, BGP, EVPN-MH, routes, duplicate, logs) still report
  it healthy.
- **Families:** Physical & Optical, RoCEv2 Congestion, and Hardware & Control.
  The cards at the top count them, and a click on a card filters the table.
- **Table:** Severity, Risk Score, Horizon, Device, Port / Sensor, Family, Raw
  Status (what the analyzer of that domain says now), Peer Z, Top Risk Signals
  and Recommended Action, with a search box and a CSV download. **About**
  opens the scoring reference with the version of the model.
- **Export:** `/predictive/export_json`, see
  [machine-readable exports](#02j-machine-readable-exports-public-api).
- **Skip it:** `SKIP_PREDICTIVE=true` in `/etc/nfa.conf`, or **Setup → Run
  NFA → Collection options**; see [CLI tools](#09-cli-tools).

## [02n] assets, device configurations and transceivers

Three pages list what the switches are, what they are configured with and
which modules they carry.

### Assets

**Devices → Assets** (`/assets.html`) is the device inventory: one row per
switch with Device Name, MAC Address, IP Address, Serial Number, Role, Model,
Release, Uptime, Status and Last Seen. The name leads to the page of the
device, for an operator to the device on the [map](#02q-topology-maps).
A switch that lets NFA in but wants a password for `sudo` says so beside its
status: what needs root there is not read, and its reports stay partial. One
that does not answer says when its neighbors still see it over LLDP: it runs,
and what is broken is its management link or its login. `factory password` stands there when
`cumulus` still has the password that the switch was shipped with, and `factory password in NVUE` when
only NVUE still has it: the next `nv config apply` would give it back to the account. Set another one with
`nv set system aaa user cumulus password`, `nv config apply` and `nv config save`. **Not so on a switch that is configured by
files** (`/etc/network/interfaces`, FRR): NVUE writes over them when it applies, and `passwd` makes it apply as well. Put
`PASSWORD_NVUE_SYNC=no` into `/etc/default/nvued` there first, and then run `sudo passwd cumulus`. The
switch itself looks that up and says where it is; neither a password nor its hash leaves it. This stands
on this page alone, for admins: it is no finding of another one and goes out in no message.
**Download CSV** saves the table. An
admin also has **Edit Devices**, an editor for `devices.yaml`, and **SSH
Setup**, which sends the collector key to the selected switches and prepares
sudo there (see [SSH setup](#08-ssh-setup)). The page follows the selected
[Analysis Scope](#02g-switch-lifecycle-and-analysis-scope).

### Device configurations

**Devices → Device Configs** (`/dev-conf.html`) shows the configuration that
`get-conf` collected from each switch, every 12 hours by default (see
[cron jobs](#04-cron-jobs-auto-setup)). **NV-SET** is the applied
configuration (`nv config show -o commands`), **YAML** the startup
configuration (`/etc/nvue.d/startup.yaml`); the two differ while an applied
change is not saved. The line under the name of the switch says when it was
collected: a switch that cannot be read keeps its last configuration.
**Download All NV-SET** and **Download All YAML** take
the configurations of the whole fabric. An admin also has **Collect Configs**,
which collects at once; the page then says whether every switch was read, and
names the ones that were not. **Drift History** opens
**Config-Drift**, the change history of the collected configurations (see
**config drift** under [analysis coverage](#02-analysis-coverage)).

### Transceiver inventory

**Analysis → Transceiver** (`/transceiver.html`) lists the modules of every
port: Device, Port, Identifier, Vendor, Part Number, Serial Number, Rev, FW
Version, Cable-Byte130, Type (`copper cable`, `active optical cable`, `optical
module` and so on) and the Length that a cable says of itself, with filters for
device, model, type and firmware version, and a CSV download. Beside the filters
stands how many modules they leave; a cable counts at each of its two ends.
**Run Analysis** starts the scan on demand; it is
separate from the periodic monitoring. The same rows are at
`/transceiver/export_json` and `/transceiver/export_csv`. The page follows the
selected [Analysis Scope](#02g-switch-lifecycle-and-analysis-scope).

## [02o] LLDP results, problems and archive

The **Wiring** pages compare the cabling LLDP reports with `topology.dot`:

- **Results** (`/lldp.html`): one row per port with Local Device, Local Port,
  Port Status, Expected Neighbor and Expected Port, Active Neighbor and Active
  Port, Status (`FAILED`, `WARNING`, `NO INFO`, `SUCCESS`) and Connection
  Health, and the rack and U position of both ends where a
  [rack mapping](#rack--unit-mapping) is loaded. Under a `DOWN` stands why,
  when the switch holds the port down itself, `shut by the switch: BPDU guard`, or when somebody has shut it
  there, `administratively down on the switch`.
  A cable is wrong when its far end says another name or port than the plan, and
  `NO INFO` when it says nothing that can be compared: `The neighbor sends no name`
  is the network card of a server, whose firmware speaks LLDP by itself (start
  `lldpd` on the server), and `its port has no interface name` is the right device,
  such as ESXi or a router that sends the description of its port. The plan can
  name a port in the long or the short form of its maker, `Ethernet1/49` or `Eth1/49`,
  or by its number, `1/49`. A device whose name has blanks stands there with dashes.
  In the plan of two sites a switch is `leaf01.ams`, as in the list of devices; what
  it calls itself may leave the site out.
  The cards count Total,
  Successful, Failed and Warning ports and those with No Information, and a
  click on a card filters the table. **Download CSV** saves it, problems
  first. An admin has **Edit Topology** there, which changes `topology.dot`
  and can run NFA again with **Save & Run NFA**. The page follows the selected
  [Analysis Scope](#02g-switch-lifecycle-and-analysis-scope).
- **Problems** (`/lldp-problem.html`): the rows of the last run that are not
  successful, by themselves.
- **Archive** (`/archive.html`): the problem lists of earlier runs, by date
  and time. Choose one to read it, and a second one to compare the two.
- **Fabric-Check** and **BMC** are described under **fabric check** in
  [analysis coverage](#02-analysis-coverage) and under
  [BMC connections](#02k-bmc-connections).

Point at a device in the Results table, or in the table of any analysis page:
a pin beside the name opens it on the [map](#02q-topology-maps), and on a
neighbor it opens the cable of that row. **Problems** has the pin at the
heading of each device, the Matrix has **Show on Map** in its detail panel.

A port can hear more than one LLDP neighbor. The LLDP agent in a NIC's
firmware sends no system name and no interface name; next to the host's own
complete record on the same port it is ignored. A BMC that uses its server's
short name under another DNS domain is not taken for a second site: the cables
planned for that name show which domain is the server's. When two servers use one hostname, the
row lists the switch ports that hear it: **Results** says `Ambiguous LLDP neighbors on remote
port: leaf-a:swp1, leaf-b:swp1`, **Problems** `remote=leaf-a:swp1,leaf-b:swp1`.

### Cabling Matrix

Select **Wiring → Matrix** (`/matrix.html`) or **Cable Check → Matrix**.
The table and summary count local ports. The matrix pairs reciprocal LLDP
records by both expected device and port identities and displays a separate
mark for every parallel cable. The detail panel shows each reporting end.
A blank grid position has no record in the current selection. The matrix
covers the same links as the LLDP report, which excludes management links
on `eth0`. OOB fabric switch links are included.

**All** includes compute, front-end, OOB, edge and unclassified links.
Fabric labels use topology groups and device naming conventions. Compute
grids show a server per row and a column for each leaf by plane and rail,
`R1`, or `R1 su2` where every unit has a leaf of its own for that rail.
Other grids compare device pairs. Use the role filter to see storage and
edge connections within a fabric. Open **View in Matrix** in a Results detail row to carry the selected
device and status filters and focus that link. **View in Results** returns
to the reporting port. Matrix applies Analysis Scope before grouping the
links. The CSV export keeps one record per reporting port for the filtered
links, including those on later grid pages.

**Cabling health** distinguishes device and port mismatches, a down link,
missing LLDP, an unreachable collector target and unresolved observations.
Reachability requires a topology from the same LLDP scan. Select a cell and
then a group to highlight shared paths. Group counts refer to visible links.
A cluster suggests where to inspect the cabling. Check labels and patch
positions before drawing conclusions about hardware.

For physical groups, add optional `Compute Tray ID`, `Shuffle Box ID`,
`Cassette ID` and `Shuffle Port` columns to the P2P workbook, or use
`compute_tray_id`, `shuffle_box_id`, `cassette_id` and `shuffle_port` per
JSON record. Repeat the values on every applicable cable row. Use a unique
box ID per fabric and a unique tray ID per rack (per fabric if racks are
absent). A cassette belongs to a specific box. Upload and activate the
updated design in Inventory. Plans without those fields still work.
Only a matched design with a resolved port can supply physical groups.

**Link quality** uses separate BER, pre/post-FEC and link flap reports
for the visible local ports. Incomplete or stale evidence leaves a link
unrated unless there is a confirmed warning or critical reading. A switch that
was not read leaves its own links unrated, not those of the others. **Refresh
quality** reads the latest reports without running another collection.

## [02p] Fabric dashboard

**Fabric** is the page NFA opens with (`/start.html`): the last completed
collection in numbers. It has four figures for the whole fabric, a row of
shortcuts, and one row of cards per analysis. A click on a card or on the
title of its row opens the report behind it. The page is always fabric-wide:
the [Analysis Scope](#02g-switch-lifecycle-and-analysis-scope) does not
filter it. The name above the logo is `NFA_HOSTNAME`
(see [guided web setup](#03b-guided-web-setup-setup-page)).

### Network Health Overview

| Figure | What it counts | A click opens |
|--------|----------------|---------------|
| **Total Devices** | the devices of the Assets report | Assets |
| **Total Interfaces** | the largest port count among the Optical, BER and PFC/ECN reports | the report that has it |
| **Overall Health** | one percentage for the fabric, see below | Hardware Health |
| **Open Issues (all domains)** | everything the analyses flag, warnings included, see below | the list of what it adds up |

**Overall Health** is the average of eight shares, each the part of a
population that has no critical finding: devices that answered (Assets),
LLDP connections that did not fail (of those that were ever plugged), BGP neighbors, Ethernet segments
(EVPN-MH), optical ports (unplugged ports, ports that are not in use and ports without diagnostics are
left out), BER ports, link-flap ports and devices (Hardware). Warnings do not
lower it, except in Assets, where every device that is not successful does.
Log messages are not part of it. The result is rounded down, and it stays at
99% or below while one hard failure is open. A switch that does not answer
lowers Assets, and it counts as not healthy in each report that could not read it, except in
LLDP, where its neighbors see its links: with 3 of 10 switches silent the figure is 73%. One that lacks more is left out of the average, and so is an
analysis that is switched off. The figure reads `N/A` when a report cannot be read or when the
reports are not current: while a collection is running, after one failed, or
past the freshness window; holding the pointer over it names the reason. It is green from 95%, light green from 85%, orange
from 70% and red below.

**Open Issues** is a sum, not a count of critical findings. A click lists what
it adds up, and every line leads to its page:

- Assets and LLDP: failed, warning and no-information rows. A port of the plan that has had no link so far, whose cable
  nobody has plugged yet, is counted apart (**Never Connected**, with the pointer on the card their names) and is no issue, and neither is a server of the plan
  that is there and has not spoken LLDP for a week, or not since the update to 0.1.90. The pages of the cabling show both as before: what is missing there is looked for
- Ports that their switch has shut (BPDU guard, link flap protection) and that are not in the
  plan. One of the plan is a failed row of LLDP
- BGP, BER, Link Flap and Hardware: critical and warning
- BGP update storms: the switches with a session in one
- EVPN-MH: critical, warning, bypass active, inactive or down
- MLAG: pairs that are critical or have a warning
- EVPN: switches with a VNI that reaches no other switch
- Optical: critical, warning, down, unplugged and unknown ports
- PFC/ECN: ports without a usable sample yet, and discarding ports
- Logs: critical, error and warning lines; a line that more than five switches
  wrote is one issue, named with its text
- Duplicates: active and quiesced IP duplicates, confirmed MAC conflicts, and
  possible loops: ten or more MACs of a VLAN that move between the same switches
  are one issue
- Route anomalies that are not over: a VRF without its BGP routes, until they are back, for a
  week at most; and for a day at most a VRF that disappeared, until it is back, and a table of
  50 routes or more that lost more than a fifth of them in one scan, until most are back
- Fabric check: MTU, speed, FEC and autoneg mismatches, configured against
  running MTU, ports without a VLAN of their configuration, switches in maintenance mode,
  switches that are not as configured, and configurations that disagree
- one for every analysis that is partial or unavailable (the list names
  them), and one while the reports are not current

Most lines name the first five of what they count, such as the BGP sessions, the
critical ports or the switches, and say how many more there are where that is known.

A switch that does not answer is one issue. Its ports without information, and
the reports that are partial because of it alone, are not counted again. A switch
that answers without its LLDP, because `lldpd` has stopped there, is one as well,
with its name. A changed configuration is no issue: it stands on its card and on the
Timeline.

The card **Route Anomalies (24h)** counts the ones that are over as well. It is red
while one is open and orange for the rest of the day.

Hard failures are red in the list and the rest is orange. The number itself
is red when at least one hard failure is open, orange when there are only
warnings, and green at zero.

### Quick Tools

Shortcuts to **Search**, **Tracepath** and **Topology**; an admin also has
**Setup**, **Provision** and **Inventory**.

### Analysis rows

| Row | Cards | Report |
|-----|-------|--------|
| **Hardware Health Analysis** | Total Devices, Excellent, Good, Warning, Critical | Hardware Health |
| **Log Analysis, last 3 hours** | Total Devices, Critical, Warning, Error, Info | Logs |
| **Asset Analysis** | Total Devices, Successful, Failed, Warnings, No Information | [Assets](#assets) |
| **LLDP Topology Analysis** | Total Ports, Successful Ports, Failed Ports, Warning Ports, No Information, Never Connected | [LLDP Results](#02o-lldp-results-problems-and-archive) |
| **Config Drift Analysis** | Configs Tracked, Devices Changed (24h), Devices Changed (7d), Missing Configs | Config Drift |
| **Routes Analysis** | Routes (Fabric-wide), VRFs on Switches, with mgmt, Route Anomalies (24h), Stale Devices | Routes |
| **BGP Neighbor Analysis** | BGP Devices, Total Neighbors, Established, Down/Problem, Health Ratio | BGP |
| **EVPN Summary** | Unique VNIs, L2 VNIs, L3 VNIs, Type-2 Routes (MAC/IP), Type-5 Routes (IP Prefix) | the EVPN part of the BGP report |
| **EVPN Multi-Homing Analysis** | Local Ethernet Segments, Healthy, Inactive / Down, LACP Bypass Active, BGP Inconsistent, Orphan ESI, MLAG Pairs with a Problem | [EVPN-MH](#02a-evpn-multi-homing-analysis) |
| **Duplicate Address Analysis** | Active IP Duplicates, Quiesced IP Duplicates, Confirmed MAC Conflicts | [Duplicates](#02e-duplicate-address-detection) |
| **Link Flap Detection** | Total Devices, Ports and Bonds, Stable, Problematic, Stability Ratio | Link Flap |
| **Optical Diagnostics Analysis** | Total Ports, Excellent, Good, Warning, Down, Critical, Unplugged, Unknown | Optical |
| **BER Analysis** | Total Ports, Excellent, Good, Warning, Critical, Not Graded | BER |
| **PFC/ECN Analysis** | Ports Checked, Counters Available, Ports Marking ECN, Paused by Peer (PFC RX), Asked Peer to Pause (PFC TX), Ports with Discards | [PFC/ECN](#pfcecn-report), each card with its filter |
| **Fabric Check Analysis** | Links Checked, MTU Mismatches, Speed Mismatches, Config ≠ Running MTU, Ports without their VLAN | Fabric Check |

What each analysis collects is under
[analysis coverage](#02-analysis-coverage). A card reads `N/A` when its
analysis is switched off under **Setup → Run NFA → Collection options**,
when its report cannot be read, or when the reports are not current. A
mismatch card of **Fabric Check** also reads `N/A` when there was nothing to
compare, for example because no collected configuration sets an MTU. A card
that counts critical and warning findings together (**Down/Problem**,
**Problematic**) is red when one of them is critical and orange when all are
warnings. The card of the MLAG pairs is there when switches run MLAG.

### Last Updated and refresh

**Last Updated** is the time the last collection finished, not the time the
page was opened. What follows it says what is happening:

| After the time | Meaning |
|----------------|---------|
| nothing | the cards show that collection |
| `collection in progress; showing previous report` | a collection is running; the cards change when it is published |
| `latest collection failed; showing previous report` | the last run did not publish; see [troubleshooting](#13-troubleshooting) |
| `publish blocked: server disk full (...)` | the web filesystem had no room for a new report |
| `last completed collection, 47 min old; not current, so the cards show N/A` | no collection finished within the freshness window (see [cron jobs](#04-cron-jobs-auto-setup)) |
| `NFA does not answer; showing previous report` | the page does not reach the NFA server; it asks again every few seconds |
| `NFA does not answer, so the cards show N/A` | the same for longer than the freshness window: this says nothing about the switches |

Until the first collection of a new install has finished there is no report to
show: the time is `N/A`, with `no scan yet`, `collection in progress` or
`latest collection failed` behind it, and **Open Issues** is `N/A` as well.

This page and the analysis reports show their times on the clock of your
browser, whatever time zone the server is in. A log line keeps the time of
the device that wrote it.

The page does not have to be reloaded. Every five seconds, and when its
browser tab comes back to the front, it asks NFA whether a new collection
was published, and it reads the cards again as soon as one was; it also
reads them every two minutes. All cards of one view come from the same
collection: when a new one is published while the page is reading, it reads
again instead of showing numbers of two collections side by side.

## [02q] topology maps

The three pages under **Topology** draw the same thing: the devices and
cables of the last LLDP scan, laid over the plan in `topology.dot`.

| Page | What it is for |
|------|----------------|
| **v3** (`/topology/v3.html`, 3D preview) | the whole fabric at once: networks, planes and rails, health, traffic and paths. The **Topology** card of the Fabric dashboard and the links of the other pages open this one |
| **v2** (`/topology/v2.html`) | the same in two dimensions, laid out by how the devices are cabled; the one to read a fabric from and to export |
| **v1** (`/topology/main.html`) | rows by the layers of `topology_config.yaml`. An admin edits those layers here (**Edit Order**) |

A cable has one of four states: **Normal**, **Missing** (planned, and either
not found or on a port that is down), **Unexpected** (found, but not in the
plan) and **No LLDP** (the port is up and its neighbor says nothing). Servers
and other endpoints often send no LLDP: their silence is counted, but it is
not a problem.

The maps draw the devices of `devices.yaml`, the endpoints that its
[`endpoint_hosts`](#endpoint_hosts-optional) names, and every server that has a
cable in the plan. What a switch hears beside them, a switch that somebody has
plugged in for one, stands in a list of its own under **Problems**: **Not on this
map**, with the switch, the port and the name that LLDP gives for the other end.
It is no problem by itself and counts as none, because in a fabric whose plan has
no servers each of them is there. Where the plan has another device at that port,
the row of the missing cable says so too ("border-02 swp10 is cabled to ..."). With
`topology: full` in `topology_config.yaml` the maps draw every neighbor that LLDP
reports, those without a cable in the plan as **Unexpected**: right for a fabric
whose plan has its servers as well.

All three pages have the same tools:

- **Problems** lists what needs a pair of hands, one row per cable: the
  state, both ends with port, port status, rack and unit, since when, and
  what else is known of the two ports, for example where the plan sends a
  cable that is in the wrong place, or why the switch holds a port down
  itself. The end at the switch comes first. A
  device the last scan could not read has a row of its own; its cables stand
  at the end of the list, because they may be fine. A click shows the row on
  the map, and **CSV** saves the listed rows for whoever goes into the data
  hall. Rack and unit come from the cabling workbook or the
  [Rack / Unit Mapping](#rack--unit-mapping).
- **Changes** lists what the last scan found different from the one before
  it, or what changed in the last 24 hours or 7 days: cables and devices that
  went missing, came back, were added or were removed. Seven days are kept
  (2,000 changes at most), from the first scan after the installation or the
  update on.
- **Search** finds a device by name, management IP or serial number.
- **Copy link** copies the address of what is on screen, to send it to
  someone: `?device=leaf-07` is a device, `?device=leaf-07&peer=spine-01` the
  link between two, `?device=leaf-07&to=leaf-31` a traced path. Whoever is
  not signed in gets the view after signing in.
- The time shown is that of the LLDP scan. It turns amber and says `Old data`
  when no newer scan has arrived within the freshness window and ten minutes more (see
  [cron jobs](#04-cron-jobs-auto-setup)): look at the collection before you
  act on the map.
- A page that stays open takes in new scans by itself. What is selected,
  typed or scrolled to stays as it is.

**Topology v1** draws the rows of `topology_config.yaml` from top to bottom
(**Vertical**) or from left to right (**Horizontal**); under **Force** the
cables pull the devices into place. A row that does not fit the window is
broken into lines, and the devices of one rack stay together. Drag a device
to move it, or pick several with **Select** and drag one of them. They stay
where you put them when a new scan arrives, until the page is loaded again.
Right-click a device for its port details, to hide or isolate it, or to try
it on another layer or with another icon; right-click a cable to copy it as
a line for `topology.dot`. **Reset** ends hiding, isolation and highlighting.
This page has no path trace: a link with `to=` shows the device the path
starts at.

**Topology v2** (the second page under Topology) draws the same data with
animated links and groups devices by how they are cabled: fabrics that share
no switch become separate blocks, pods under shared spines are framed, and
servers sit under the leaves they connect to. Device names play no part. To
decide the grouping yourself, give a `topology_config.yaml` category an
optional `group`: `"Frontend"` names the block, `"Frontend/Pod 1"` also the
pod. The first Topology page ignores `group`.

**Fit** shows the whole drawing in the window. **Wide** is for reading it:
the fabrics stand side by side on one set of rows, so that the servers, the
leaves and the spines of every fabric are on the same line and a fabric with
more layers rises above the others. The rows are spread over the height of
the window and the drawing has the size it reads best at. It opens on the
fabric with the most rows; what is to the left and right is reached by
dragging. The page remembers which of the two was chosen, and an export
saves the drawing as it is laid out.

Drag the drawing from any place, also from a device or a cable; scroll, or
use two fingers, to zoom. **Shift+click** on a second device, or **Trace a
path from here** in the panel, shows the shortest paths between the two, and
the panel names one of them. **Problems Only** takes the healthy links away,
but not those of a traced path. On a drawing with more than 600 links the
healthy ones stand still until you choose how they move.

Topology v2 also works without `topology_config.yaml`: the devices of
`devices.yaml` are drawn as switches, everything else LLDP reports as an
endpoint, and the rows follow the cabling (endpoints at the bottom, each
switch as many hops above them as it is away). The status line then says
`rows from cabling`. A configuration file, when present, decides layers and
icons as before.

Clicking a switch in Topology v2 opens a panel that puts what NFA knows about
it in one place, read from the documents every pipeline run publishes
(`monitor-results/export/*.json`, the log summary and the device's scan table):

- a verdict (`ok`, `warning`, `critical`, or `no analysis data` where nothing
  could be judged) with the findings behind it, each a link to its analysis
  page: BGP sessions the BGP analysis flags, hardware
  health, flapping ports, ports with bit errors or optical findings, Ethernet
  segments that are not healthy, a broken MLAG pair, a VRF that lost its routes,
  links whose ends differ, ports without a VLAN of their configuration, a maintenance mode and what
  the switch does otherwise than its configuration says (Fabric Check), duplicate IP and MAC addresses and possible loops, ports that discard packets,
  critical log messages, wiring problems. A
  configuration change is listed but does not change the verdict; critical log
  lines flag a device as `warning`, because they are history rather than state
- role, group, rack / unit (when Inventory holds locations), loopback, uptime
- routing: the device's AS (the one its BGP neighbours see it with), sessions
  established / not established, address families and route counts
- bonds with their member ports and what backs each one up: the EVPN
  multihoming peer or the MLAG peer link (whether a bond is up on both
  switches of an MLAG pair is on the MLAG page), and the per-cable link table

On the drawing, a red dot at the lower right of a device marks a critical
finding; warnings are shown in the panel and the tooltip only. The numbered
badge at the upper right is the wiring (LLDP) one, as before. A bracket
labelled `EVPN-MH` or `MLAG` joins two neighbouring switches that share
Ethernet segments or a peer link. Servers and hosts are not analysed and get
no verdict.
The analysis documents are read again every five minutes; the panel says when
they were written, and which of them are old or could not be read.

**Export SVG** and **Export PNG** save the whole drawing, not just the part
the window shows, with a legend of the link states underneath. The file shows
what is on screen (a selected device, a traced path, Problems Only) as a still
picture: links are solid and nothing moves. The SVG carries its own styles, so
it opens the same in a browser, an office document or a drawing program; the
PNG is drawn at twice the size for sharp text, less for a very large fabric.

**Topology v3** (3D preview) uses the same devices, cables and LLDP states
as Topology v2. Each fabric occupies a dome. Rings represent layers, with
pods in sectors. East-west compute planes appear side by side. Servers
attached to several planes occupy a shared layer, so a GPU server appears
once even when it connects to two planes and the frontend.

- **Fabric** selects all networks, all compute planes, or one network.
  **Rail** selects the corresponding leaves and their upstream switches.
  Plane groups come from topology configuration or device names. Rail
  numbers come from rail groups, explicit name suffixes, leaf numbers or,
  as a fallback, natural leaf order within the plane. Verify inferred rails
  against the cabling plan. **Endpoints** hides or restores attached devices.
  Counts, neighbours, problem stops and paths use the visible graph. A
  search, a row of a list or a link leads to any device, and sets a filter
  back that would hide it.
- **Health** selects LLDP, reachability or both. The problem tour covers
  missing and unexpected links, silent switch-to-switch links and unreachable
  devices. Silent endpoints keep their No LLDP count without raising a
  problem. Select a legend entry to highlight every matching cable pair.
  **Problems only** hides healthy links except during a path trace. Use
  **N** and **P** to visit problems. Several links at one device can share
  a stop. The count between the two arrows opens the list of problems and
  says how many lie outside the chosen fabric or rail. A new scan does not
  send the tour back to its start. A failed refresh leaves the previous
  drawing visible with a notice.
- **Traffic** requests five-minute port rates from the local Prometheus proxy
  on demand. A pair shows the highest measured port utilization across both
  ends and directions. A missing speed or sample leaves the pair unmeasured.
  LLDP problems retain their colour. Traffic and redundancy labels do not
  add health findings.
- **Path trace** or **Shift+click** on a second device shows all shortest
  physical paths. Expand each hop to inspect port pairs. One non-missing
  cable keeps a pair connected. **Normal LLDP only** requires a confirmed
  cable. Servers cannot relay traffic. Firewall transit is optional.
  Simulating a device or pair loss compares the path counts without changing
  the network. A failed management check alone does not remove a path.
  To inspect forwarding, enter two IPv4 addresses and optional VRFs and open
  **Tracepath**. Compare both directions using saved route scans. Neither
  view sends test packets.
- Drag to rotate, right-drag or Shift+drag to pan, and scroll to zoom.
  **Fit** (F), **Top** and **Find device** (/) move the camera, and a
  double-click flies to a device or a link. **Views** saves the camera,
  filters and endpoint and problem settings in this browser. **PNG** exports
  the drawing and its labels.
- Click a device to inspect its neighbours, both ports of every cable, its
  inventory and what the analyses found: the findings of Topology v2, each
  with the time of its analysis, and their verdict. A cable with a problem is
  no part of this verdict; a line beside it says so. They stay in the panel.
  The drawing, its colours and the problem tour show the cabling only. For
  managed devices, admins also get **Open device page** and **Console**, which
  opens that device in a new tab.

WebGL2 is required. Browsers without it get a link to Topology v2.
`?demo`, `?demo=big` and `?demo=networks` draw example fabrics without
requesting live data.

## [03] configuration files

edit these files:

```
~/nfa/devices.yaml             # add your switches (required) - used by pping, zzh, send-cmd, get-conf
~/nfa/tracking.yaml            # lifecycle state overrides and transition metadata
~/nfa/bmc.yaml                 # expected BMC switch/port/MAC/hostname mappings
~/nfa/topology.dot             # expected cable connections
~/nfa/topology_config.yaml      # optional: customize device layers/icons (supports regex patterns, in any letter case)
~/nfa/notifications.yaml        # optional: slack alerts + thresholds
~/nfa/commands                 # optional: commands for send-cmd
```

What `topology.dot` and `topology_config.yaml` make of the maps is described
under [topology maps](#02q-topology-maps).

### devices.yaml format

```yaml
defaults:
  username: cumulus

devices:
  192.168.200.111: ew-spine-01                  # simple: IP: Hostname
  192.168.200.121: ew-leaf-01 @compute_leaf     # with role: IP: Hostname @role
  192.168.200.221:                              # extended format
    hostname: gpu-srv-01
    username: ubuntu
    role: gpu
```

roles are optional tags for grouping. They are used for:
- **CLI filtering**: `zzh @spine`, `send-cmd -r leaf -c "uptime"`
- **Web UI grouping**: Device Details, Base Config deploy, and other pages group devices by role. Without roles, all devices appear in a single flat list which makes navigation harder on large fabrics.

Recommended roles: `leaf`, `spine`, `core`, `border`, `oob` (or any naming that fits your topology).

A role name may contain ASCII letters, digits, `_`, `.` and `-`, for example
`@border-leaf` or `@leaf.pod1`. A tag with any other character (a non-ASCII letter such as
`ç`, a `+`) makes the whole file invalid (`Invalid hostname for device ...`): Setup does not
save it, and no collection runs until the line is corrected. The device pickers of the web
pages, the Ask-AI inventory, provisioning discovery and the role drop-down read the tag
exactly as the collectors do: a device is listed under its plain
hostname and grouped by its role. The role tag is case-insensitive and is
shown in lower case (`@Border-Leaf` is the role `border-leaf`), also in the
Base Config device list and the OS upgrade candidates.

IPv4 and IPv6 management addresses can coexist in the same inventory. See
[IPv6 support](#03c-ipv6-support) for YAML/CSV examples, discovery inputs,
link-local interface scopes and the current support boundaries.

### tracking.yaml format

```yaml
version: 1
default_state: commissioning

switches:
  leaf-01:
    state: handed_over
    changed_at: "2026-07-07T10:30:00Z"
    changed_by: admin
    note: "Accepted by operations"
```

Valid states are `commissioning` and `handed_over`. Switches absent from this
file default to `commissioning`. The **Provision → Handover** workflow
maintains the transition metadata; this file does not define inventory.

### endpoint_hosts (optional)

add extra hostnames for topology visualization in devices.yaml. supports exact names and wildcard patterns:

```yaml
endpoint_hosts:
  - border-router-01      # exact hostname
  - "*dgx*"               # pattern - all devices containing "dgx"
  - "leaf-*"              # pattern - all devices starting with "leaf-"
  - "*-gpu"               # pattern - all devices ending with "-gpu"
```

patterns are matched against devices found in LLDP neighbor data.

## [03a] Inventory & Bootstrap (admin only)

The standalone **Inventory** page (`/inventory.html`) is a design-import and
bootstrap workspace; it is different from the operational device table under
**Provision → Inventory**.

- upload P2P cabling and IP allocation workbooks (`.xlsx` / `.xlsm`) or parsed
  P2P JSON. A cabling sheet names a device and a port for each end of a cable:
  as Source/Dest columns, under a Source/Dest row, or as the same column names
  twice, also mirrored and with the numbers a spreadsheet table gives repeated
  names (`Port2`, `Name3`). Other usual words are read as well: `Source Device`
  and `Dest Device`, `A-End Port`, `Device B`, `From` and `To`, `Switch Port` and
  `NIC`. A name, rack or unit in a merged cell counts for all of its rows. A
  master or summary sheet whose cables are all on other sheets is not counted
  twice. The ports of patch panels, cassettes and trays between the two ends are
  passed over. What is not read is named in the card of the upload: a sheet with device
  and port columns, a hidden sheet with cables, a second table to the right of the
  first, another device or port column (`Console Port`, a second cable in the same
  row), and rows where Excel has made a date of a port or a unit (`1/1`, `1-8`:
  format such columns as Text). When two tabs with the same
  cable suggest different networks, a tab named after an InfiniBand or compute
  network (IB, NDR, XDR, DGX, Rail ...) decides; Leaf, Spine or SU alone fits
  any network and does not. A cable that only such a tab has counts as
  InfiniBand: the scope Switch-to-switch leaves it out and says so. It counts as
  Ethernet when both its ports are `swp` ports, or the tab has ETH or Ethernet
  in its name, unless the name says IB, NDR, XDR, UFM or InfiniBand
- an address plan has one sheet for all, or a sheet for each network: switches
  (`Hostname`, `Role`, `Mgmt IP`, `Loopback0`, `ASN`), servers (`Hostname`,
  `Interface`, `IP Address`, or a column for each address), subnets (`Name`,
  `Subnet`, `VLAN`, `VRF`, `Gateway`) and links (`Source` and `Destination` with
  `Interface` and `IP`). An empty column parts two tables beside each other, and
  a merged cell counts for all of its rows. A switch has the management address
  of whichever sheet names it, also as its interface `eth0`; one sheet may use
  its short name and another the full one or the label in the column `Device`,
  as long as only one device has them. The card of the upload names what is not
  read: rows with an address and no name, AS numbers it cannot read, columns
  with addresses, and rows from the 100,000th on
- upload a simple Rack / Unit Mapping (`.csv` / `.xlsx` / `.xlsm`) when a
  complete P2P cabling workbook is unavailable
- retain recoverable versions and explicitly choose which version is the
  active design
- run deterministic duplicate-port, breakout (including unproven or mixed
  breakout widths of three-part ports), blank/TBD endpoint, duplicate
  cable/record and allocation checks without AI. **Validate** names one address
  on two devices, the network or broadcast address of a subnet, a server on a
  gateway, a gateway outside the subnet and a VLAN that lies in another. What a
  plan shares on purpose is none of these: a gateway on every leaf, a VTEP
  address on both switches of a pair, a virtual address, one address in two VRFs
- preview and confirm generation of `topology.dot`, `devices.yaml`, and
  `topology_config.yaml`. The `topology_config.yaml` draft follows the design:
  the P2P cabling says which switch families are one fabric and which row
  each is in (a power cable is no cable of a fabric). Every fabric gets a
  layer range of its own (the OOB plane first); two fabrics that use the
  same roles are told apart where they share no cable and their switch
  names differ (`fe-spine-*`, `be-spine-*`). The planes of one fabric
  (`ew-p1-*`, `ew-p2-*`) share their layers and are named as its pods in
  `group`, and every server of the P2P design sits below the fabric most of
  its cables go to. The patterns are written for the names `topology.dot`
  has: the display aliases apply to both. Without a P2P design the
  rows follow the role and host names. In the `devices.yaml` draft the role
  of a device is its group in the Ansible inventory (`inventory/inventory.ini`,
  else `inventory/hosts`, of the Ansible directory NFA is set up with); a
  device no group lists has the Role of the IPAM design, and without one the
  role its name tells. A sheet without a Role column does not contradict one
  that has it, and `TAN Leaf` is the same role as `tan_leaf`. A short name
  stands for a full one (`leaf-01` for
  `leaf-01.example.com`) only where one switch of the design has it. The
  inventory is read as INI: a file without a `[group]` gives no role, and
  the preview says so. **Roles: IPAM design** leaves the inventory out
- choose switch-to-switch, full-fabric, Ethernet-only or InfiniBand-only topology scope. The
  preview says which links the scope leaves out because their tab counts as
  InfiniBand, which ones have a name that `topology.dot` cannot hold (a blank, as
  in `HCA 1`), and which switches of the plan are not in `devices.yaml`

Generated files are never applied silently: every candidate is previewed
(including a diff where applicable) and requires confirmation. The active
design is published as `active-p2p.json` / `active-ipam.json` for Ask-AI and
Fabric Migration enrichment.

**Port spellings.** A workbook port may be the name the switch gives it
(`swp64s1`), `port/sub` counted from 1 (`64/2` is `swp64s1`, `64/1` also
answers for an unsplit `swp64`, and is that port in a generated `topology.dot`
where the last LLDP run lists it unsplit, unless the workbook writes a whole port
above it on that switch without a slash, such as `65`) or the port number alone (`64` is `swp64`).
No port has more than eight lanes or a lane 0: `1/49`, `1/0/24` and `1/1/48` are unit,
slot and port of another make and stay as they are, with the other ports of that chassis
or stack (`2/3` beside `1/33`). LLDP compares them with the number in
`Ethernet1/49` and `Gi1/0/24`.
A hyphen between the numbers reads as the slash: `64-2` is `64/2` and
`31-2-1` is `31/2/1`. The design keeps the port as the workbook wrote it. A
port that is not made of numbers alone (`BF3-1`, `eth1-2`) is left as it is,
and every device is read alike: a server port written `1-1` is named
`swp1s0` in a generated `topology.dot`, as one written `1/1` is.

**Three-part ports and breakout width.** A workbook port written
`port/group/sub` (for example `1/2/1`) is converted to a breakout sub-port
name with one width per port, so a switch may mix 2x, 4x and 8x splits. The
port's own rows decide when only one split fits them (`1/1/1` to `1/2/4` can
only be 8x). Otherwise **Generate topology.dot** and **Validate** take the
width from the interfaces the switch reported in the last LLDP run
(`lldp-results/lldp_neighbors.json`, used while it is less than 24 hours old;
a design label finds its switch through the display aliases): a port the
switch lists as `swp1s0` and `swp1s1` is 2x, and an unsplit port written
`X/1/1` becomes `swpX`. Without that file the widest three-part port of the
same switch decides and an unsplit `X/1/1` is written `swpXs0`. **Validate**
reports `breakout-width-ambiguous`, with every candidate name, for each port
whose sub-port names nothing proves: the width was borrowed from another
port, or the rows stop at group 2 of a port with 4 or 8 sub-ports, which fits
two groups (the reading used) as well as one group per leg. It reports
`breakout-mixed-width` when a switch is known to mix widths. Check the named
`swpN` on the switch before applying a generated `topology.dot`. An FQDN and
the short name of one switch are one device; two FQDNs that share only their
first label (`leaf-01.site-a`, `leaf-01.site-b`) are two.

On the LLDP **Results** page the Design vs Actual panel fits each three-part
design port to the ports of the current LLDP report; a port counts when the
switch lists it (Port Status UP, DOWN or UNKNOWN) or a neighbor advertises
it. A neighbor on a different breakout leg than the design names is a
`Mismatch`, and the row of the leg the cable really sits on shows
`Design Unresolved` when the design has no row for that leg. Where the report
cannot prove the sub-port (the width was borrowed from another port, or the
live sub-ports fit two notations), every candidate lane of the design port
still counts as a match. Beside a row with `NO INFO`, such as a server without
`lldpd`, the panel says `Not Verified`. Design ports that do not resolve to one sub-port
(two-part `49/1`, plain `49`) keep the notation-tolerant comparison.

The Fabric Migration design join, the Ask-AI design lookup and incident
correlation, and the P2P Sheet / Line / SEQ columns of
`/lldp_results/export_csv` take the breakout width of three-part ports from
the same `lldp-results/lldp_neighbors.json`. When the file is missing,
unreadable or older than 24 hours they work from the design alone. The LLDP
page itself fits against the report it shows, so for a port the two sources
describe differently the page's Download CSV and the headless CSV can name
different design lines. Where the sub-port of a design row is proven, another
leg of the same breakout port that has no design row of its own gets blank
P2P columns in either CSV; an unproven row still answers for every candidate
lane of its design port.

### Rack / Unit Mapping

**Inventory → Design Sources → Rack / Unit Mapping** accepts one device per
row with its hostname, rack and rack-unit position. Download **CSV Template**
for a ready-to-fill example, or upload an Excel workbook with the same columns:

```csv
Hostname,Rack,U-Pos
dc1-leaf-01,C1,6-7
dc1-leaf-02,C1,12-13
dc1-leaf-07,C2,6-7
```

A CSV file may be separated with commas or semicolons and has to be saved as
UTF-8 (in Excel: **CSV UTF-8**).
`U-Pos` accepts a single positive unit (`6`) or an ascending range (`6-7`). In
Excel, format that column as **Text** before entering ranges so that Excel does
not turn them into dates. A blank or invalid location, or two places for one hostname, refuses
the whole file; the message names the first such row. Two devices at one place are a
warning only: half-width switches share a unit.

Uploading stores a recoverable version and opens a **Preview**; it does not
activate the mapping. Review the matched and unmatched hostnames and any
conflicts, then click **Use Mapping**. Unmatched names may be kept for devices
that will be discovered later. Conflicting locations must be corrected before
activation. The last ten versions remain available in the same card.

LLDP **Results** and its **Download CSV** use the same hostname-to-location
mapping and include these columns:

| Device in the report | Location columns |
|---|---|
| Local device | `Local Rack`, `Local U-Pos` |
| Expected neighbor | `Expected Rack`, `Expected U-Pos` |
| Active neighbor | `Active Rack`, `Active U-Pos` |

The active P2P **cabling workbook** supplies locations where its device entries
have both rack and unit information. The simple mapping fills locations absent
or incomplete in that workbook. Repeated identical P2P locations are combined;
overlapping complete locations must agree. A simple mapping cannot be activated
while its hostnames have conflicting locations. The existing P2P design activation workflow
continues to work: if a new P2P version contains conflicting location metadata,
Inventory shows a warning and the ambiguous locations appear as `N/A` in Results
and empty fields in CSV downloads
until corrected. They are never silently selected.

Matching uses the full device hostname, ignoring letter case. It does not
guess short names or use display aliases. The Rack / U-Pos values stay the same
when switching the LLDP page's display-alias toggle or exporting with
`?p2p=1`. Devices without a known location show `N/A` in Results and empty
location fields in CSV downloads. CSV downloads group each device with its rack
and U-position, in this order:

`Local Device`, `Local Rack`, `Local U-Pos`, `Local Port`, `Port Status`,
`Expected Neighbor`, `Expected Rack`, `Expected U-Pos`, `Expected Port`,
`Active Neighbor`, `Active Rack`, `Active U-Pos`, `Active Port`,
`Status`, `Connection Health`, `P2P Sheet`, `P2P Line`, `P2P SEQ`.

Both the page's Download CSV button and `/lldp_results/export_csv` use this
layout. The P2P columns remain blank when only a rack mapping is supplied.

The selected mapping is stored with the Inventory versions in
`/var/lib/nfa/ai/inventory/locations/` and published as `active-locations.json`.
Results and the CSV export use the stored selection, so report regeneration
does not remove the mapping. It adds location
information to results and exports; it does not generate `topology.dot`, infer
port connections, change hostname labels or modify the existing P2P/IPAM
generation workflow.

## [03b] guided web setup (Setup page)

Admin-only **Setup** page (`http://<server>/setup.html`) — a guided, 12-step wizard that walks you through the whole lifecycle, from a fresh install to day-2 maintenance. A numbered rail shows the current step. Every step is also reachable directly with `setup.html?step=<name>` (`devices`, `keys`, `topology`, `config`, `aliases`, `ansible`, `notifications`, `run`, `backup`, `maintenance`, `update`, `netagent`), while Next/Back follows the recommended order.

| # | Step | What it does |
|---|------|--------------|
| 1 | Inventory | Edit `devices.yaml` — switches & credentials |
| 2 | SSH Keys | Generate the collector key, select devices, verify or authorize the key + passwordless sudo |
| 3 | Topology | Edit `topology.dot` — expected cabling |
| 4 | Topology Config | Edit `topology_config.yaml` — layout / layer / icon rules |
| 5 | Display Aliases | Optional — edit device/interface P2P and field display names |
| 6 | Integrate Ansible | Optional — point to the Ansible dir for VLAN/VRF reports, Fabric Config/Editor/Migration/Deploy and Fabric Exit |
| 7 | Notifications | Slack alerts — webhook, channel, alert types, thresholds, Test button |
| 8 | Run NFA | Collect data & validate, with live streaming output |
| 9 | Backup & Restore | Export / import a portable Setup configuration bundle |
| 10 | Maintenance | Disk-usage report & safe cleanup of old update backups |
| 11 | Update NFA | Online Git update or validated offline tarball update, with live output |
| 12 | NetAgent | Optional add-on — install the NetAgent AI agent from its archive, see its version and the state of its service |

Three places stand below the steps, without a number: **Users** (`setup.html?step=users`), who can sign
in to NFA and with which password (see [user management](#user-management-admin-only)); **BMC Mappings**
(`?step=bmc`, see [BMC connections](#02k-bmc-connections)); and **Uninstall NFA** (`?step=uninstall`).

Step 8 also exposes the update-safe dashboard instance name. `NFA_HOSTNAME`
defaults to `nfa` and changes only the title above the main dashboard logo;
it does not modify the operating-system hostname. The value is stored in
`/etc/nfa.conf`, survives native and Docker updates, and is included in the
portable Setup preferences.

The **Cable Check** card of the same step switches the login page's entry
without a password on and off (`CABLE_CHECK`, on by default); see
[cable check](#cable-check). The **Exports** card does the same for the exports,
which other programs read without a session (`PUBLIC_EXPORTS`, on by default); see
[close the exports](#close-the-exports).

The same step edits collection/get-config schedules and the Monitor, LLDP,
Assets and Get Configs SSH parallelism. Presets cover 5–30 minute collection,
6–24 hour config backup, and parallel widths up to 2000. If an existing custom
cron expression is not representable by a preset, Setup shows the real
expression and warns that saving will replace it.

Both schedules also have an **off** choice. Setup writes it as the cron
expression `0 0 31 2 *`, a day that never comes, so the cron line stays in
place and survives updates like any other schedule. With the collection off,
the fabric scan that otherwise runs between collections stays off too. **Run
NFA**, the Refresh buttons and a scan started from Search still work; reports
age until the next manual run and are marked stale after 30 minutes.

A third select sets how often the fabric scan runs between collections: every
5, 10, 15, 30 or 60 minutes (`FABRIC_SCAN_MIN_INTERVAL_SECONDS`). The scan
connects to every switch, so a longer interval halves or quarters the SSH
sessions NFA opens on a large fabric; Search then works on tables that old.
The Routes report and Tracepath read the same tables and call them stale once
two intervals have passed without a scan, never sooner than 30 minutes. A
collection whose scan ran builds the Routes report again from the new tables;
its **Last Updated** is the time of the scan it was built from.

Managed editors use revision-checked writes: loading establishes the expected
revision, concurrent external changes cause a review/reload prompt, and Save
is disabled while a request is in flight. The step rail and Save buttons mark
real unsaved changes instead of treating a visited step as complete.

The Setup and Results topology editors support `topology.dot` files up to
10 MiB of UTF-8 content. The packaged Nginx configuration allows for JSON
escaping overhead. Oversized requests show an explicit error and keep the
editor contents. Validation checks wiring and DOT syntax without computing a
graph layout. Handover history in `tracking.yaml` also supports 10 MiB.
Other managed configuration files retain their 2 MiB limit.

### SSH key distribution (step 2)

Select devices from the saved `devices.yaml` inventory before **Verify selected**
or **Distribute selected**. Search by hostname or address to select one switch
after an upgrade, or select multiple switches for a batch. IPv4 and IPv6 targets
share the same list; no devices are selected initially. The selection count
shows the scope of the next operation. Use the bulk-selection controls when
you want to target the whole inventory.

**Verify selected** checks key authentication and passwordless sudo without a
password. **Distribute selected** uses the supplied switch admin password to
authorize the existing collector key and prepare sudo only on those targets;
it does not regenerate the key. Already-trusting devices skip key copying.
**Generate**, **Import** and **Upload** replace the collector key, which locks
NFA out of every device that trusts the current one until the new key is
distributed. They ask first whenever a key exists, also when it could not be
read (the badge then says `unknown` or `unreadable`, not `none`), and the
server refuses an unconfirmed replacement. The keys that were in `~/.ssh` of the
NFA account, `id_ed25519` and `id_rsa`, stay there as `id_ed25519.before-new-key`
and `id_rsa.before-new-key`; SSH does not use them under these names.
**Retry failed devices** targets only failures from the last distribution.
Save inventory edits first and refresh the device list when the inventory changes.
The **Assets → SSH Setup** window also offers device selection before sending
keys and fixing sudo, using the same saved inventory and selected-target API.

### Display Aliases (step 5)

Edit `display-aliases.json` without leaving Setup. Device names and
interface/port names are separate maps from canonical names to display labels.
The editor supports structured rows, bulk paste
(`canonical-name<TAB>display-label`), and JSON upload/download. A table with the
label first is recognized by the names NFA knows from `devices.yaml` and the last
LLDP scan. Aliases affect
presentation only; collected source data and topology validation remain
unchanged.

The same alias editor remains available from the LLDP page. Its bulk paste
takes the label first, as a P2P table lists them (`P2P-name<TAB>real-name`),
and recognizes the other order in the same way.
Saving either editor reloads the server-normalized mapping and notifies other open NFA tabs.

### Notifications (step 7)

Configure Slack alerting entirely from the web UI — no manual YAML editing:
- **Master enable/disable** toggle
- **Slack webhook URL** + channel; Slack switched on without a webhook is saved with a warning, because no alert can be sent
- **Alert mode** and minimum repeat interval for individual-alert strategies
- **Per-type toggles** for hardware, network, system, topology, and log alerts
- **Key thresholds** (temperature, link-flap count, …) editable inline. The
  optical margin is a link margin in dB (0 to 30), not a power level in dBm;
  a negative value is refused
- **Send test alert** button — sends a sample message to verify the webhook end-to-end

Changes are validated and written atomically; existing comments and unrelated YAML keys are preserved. If the file changes elsewhere while the form is open, Setup keeps the form contents and asks you to reload/review instead of silently overwriting the newer file.

### Backup & Restore (step 9)

Export a portable Setup configuration bundle (`.tar.gz`) and re-import it on
an installed NFA host. This is a configuration-migration bundle, not a
complete runtime or bare-metal backup.

- **Included:** `devices.yaml`, `tracking.yaml`, `bmc.yaml`, `topology.dot`, `topology_config.yaml`, `notifications.yaml`, `display-aliases.json`, and a whitelist of **portable** `/etc/nfa.conf` preferences (schedules, parallelism, feature toggles, AI settings)
- **Empty inventory:** `devices.yaml` is left out of the bundle while its
  `devices:` mapping is empty (a new Docker deployment). The reply of the
  export lists `devices.yaml was left out of the bundle: it has no devices.`
  under `warnings`, and restoring that bundle does not change the target's
  inventory. The page shows that sentence after its download message.
- **Excluded from portable prefs:** host-specific paths and secrets (e.g. the
  AI API key), plus host-bound telemetry collector IP/port/VRF settings
- **Inventory designs:** the P2P cabling, IP allocation and Rack / Unit Mapping in use, in the
  parsed form the Inventory page stores (the uploaded workbooks themselves are not kept).
  A restore adds each as a version in Inventory, unless the host holds that design
  already. Where the host has no design of that kind in use it is put in use; otherwise
  it waits in the version list for **Use as Design**. A Rack / Unit Mapping that places
  a device elsewhere than the P2P cabling in use is stored and not put in use, and the
  restore names the device. A backup of designs only is restored as well. A restore on a
  release before 0.1.4 skips these entries.
- **SSH key** (optional checkbox, on by default): includes the collector key pair so the restored install can reach devices immediately. A restore with a key replaces the key pair in `~/.ssh` of the NFA account; another pair there, of either type, is set aside as `id_ed25519.before-restore` or `id_rsa.before-restore`, so that SSH uses the restored one. Bundles can already contain notification webhooks; always store them securely, especially when the private key is included.
- **Settings nobody saved** are in the bundle with the value that Setup shows for them, so a restore also takes back a change that was made after the backup.
- **Not included:** monitoring/config history, the Inventory of **Provision** (MAC addresses, serial numbers, DHCP on or off), DHCP leases and full DHCP configuration, the ZTP script and serial mapping, uploaded OS images, generated provisioning files, NFA users/sessions, private Ask-AI analysis/learnings, or active job state.
- **Before it restores**, the page says what the backup would replace and asks: the
  files, the number of devices in the backup and on this server, an SSH key, the
  settings that get another value, an API key of Ask-AI that would go, and a design of
  the Inventory that would be put in use because this server has none of its kind. The
  configuration as it was stays on the server as `nfa-before-restore-DATE.tar.gz`, with
  the SSH key and readable for the NFA account only: in its home directory, in a container
  in `/home/nfa/nfa/config`, which is on the volume. The last three stay. To go back,
  fetch the file (`scp`, `docker cp`) and restore it. A file that was damaged is in it as
  `unreadable/NAME` and is not restored, and a file, a design or an SSH key that was not
  there before stays; the page names them. When no copy can be written, nothing is changed until you
  say that it may go without one.
- **Import** restores every file to the right location, merges the portable prefs into `/etc/nfa.conf`, and applies any schedule changes to cron. The page names the settings that have another value now, first of all Cable Check, which opens pages without a password.
- **AI keys on restore:** a bundle carries the Ask-AI provider and endpoint but never a key. When the restored provider or endpoint is not the one this server's key was saved for, the key is cleared instead of being sent to the restored endpoint, and the page says so; enter the key for that endpoint in the AI settings.
- LLDPq Setup bundles can be imported on an NFA host. Restore reads `prefs/lldpq.conf` and maps the LLDPq dashboard name and monitor schedule to their NFA settings.
- **Transactional restore:** every included file is validated and staged before activation. Restore is all-or-rollback; native systemd recovery and Docker startup recovery consume retained rollback authority after an interruption.
- **Optical margin:** a restored `notifications.yaml` is held to the same range as the Setup form: `thresholds.network.optical_power_margin` must be between 0 and 30 (dB), otherwise the restore is refused.
- **Backup size limits** apply during export and restore. `topology.dot` and
  `tracking.yaml` each support 10 MiB. Other configuration files support
  2 MiB each. The expanded configuration, preferences and SSH keys together
  can use up to 32 MiB. Each active Inventory design can use up to 64 MiB.
  The complete compressed bundle, including designs, must fit in 32 MiB.
- After a successful restore, run step 8 (**Run NFA**) to refresh derived data with the restored configuration.

### Maintenance (step 10)

- **Disk usage** report for `monitor-results/` and the old update backups, plus total free space
- **Safe purge** removes only completed `~/nfa-backup-*` directories that
  contain a non-empty `COMPLETE` marker. These directories exist only when
  `./install.sh --backup` or the Setup **Take a full backup** checkbox was
  explicitly selected; ordinary updates do not create a permanent backup.
  The automatic update rollback snapshot is temporary and is removed after a
  successful update.
- deletion requires a deliberate second click within a five-second confirmation
  window; a slow multi-GB purge may continue in the background after the web
  request timeout and can be checked with **Refresh**

### Online and offline update (step 11)

The native online update uses the configured `NFA_SRC` Git checkout, or
clones the public repository into the NFA service account's home when no
checkout exists. It requires access to `github.com` and passwordless `sudo` for
the NFA service account. nginx and fcgiwrap restart during installation, so
the page is away for some twenty seconds, and with it every other site of this nginx;
the detached update continues and Setup reconnects to its log.

For an air-gapped native host:

1. Get the source archive. The source of the latest NFA build is published as
   <https://aliaydemir.com/nfa-src.tar.gz>; download it on a machine that
   reaches the internet. Or, from the root of a reviewed NFA checkout, package
   the committed revision you want to install:

   ```bash
   git archive --format=tar.gz --prefix=nfa-src/ -o nfa-src.tar.gz HEAD
   ```

2. Transfer `nfa-src.tar.gz` to the machine you use to access the web UI. Open **Setup → Update NFA → No internet on this host?**.
3. Optionally select **Take a full backup**, choose the tarball, then click
   **Upload & update**.

The offline path validates archive paths, types, and size before extraction
and runs `install.sh` from a separate extraction directory with `NFA_OFFLINE_UPDATE=1`.
Existing source checkouts and local changes are preserved. It does not use apt, pip,
or GitHub; all required runtime dependencies must already be installed. Do not
manually extract an update archive over the live installation.

In a Docker deployment the same step puts the release into the running
container and starts the container again, from the published source archive
or from an uploaded one; it does not run `install.sh`. The image itself is
updated from the Docker host. Both are described under
[Updating](DOCKER.md#updating) in the Docker guide.
When Setup shows **Docker Host Update Required**, use **Copy Commands**
and run the [Docker host updater](DOCKER.md#docker-host-updater) on the
Linux host. Copying commands leaves the running container untouched.

### NetAgent add-on (step 12)

NetAgent is the AI agent for the fabric: a program of its own, with its own
service and web UI (port 8787), that reads this NFA's inventory and results.
NFA does not contain it. Step 12 installs it from NetAgent's install archive:

1. Take `netagent.tar.gz` from the NetAgent repository, where it is kept, or
   make it in a checkout with `python3 make-install-archive.py`: that writes
   it into the checkout (the two code files, `web/`, the self-test and the
   README of one commit) and checks that NetAgent starts from it.
2. In **Setup → NetAgent** choose that file and click **Upload & install**.

The job runs as the NFA service user and shows its log on the page. It checks
the archive (regular files only, nothing outside its directory, the parts
NetAgent needs), starts NetAgent once from the unpacked copy, which fails
when the two code files are not of one version, copies it to `~/netagent` and
runs NetAgent's own installer (`./netagent --install`): that writes
`/etc/systemd/system/netagent.service` and `/etc/netagent` with `sudo`, so the
service user needs passwordless `sudo`, as for an NFA update. A new NetAgent
starts in its setup mode; the log shows the address and the login to enter
the API key with.

- **Upgrade:** upload a newer archive the same way. The new files are
  complete beside the installed ones before one of those is touched, and are
  then put in place and the service restarted: a copy that fails, a version
  that does not start once in place, or one whose service does not come up
  leaves the installed version as it was, and the service is started with it.
  The service counts as up when it is active at three looks in a row, two
  seconds apart: one that starts and ends at once is not. A first install
  whose service does not stay up ends as failed as well.
  `reports/`, `.netagent/` and `netagent.conf` stay as they are.
- **State:** the step shows the installed version, the state of the service
  and, while it runs, the link to its web UI on the port NetAgent is set to
  (`NETAGENT_WEB_PORT` in its `netagent.conf`, 8787 otherwise).
- **A NetAgent installed elsewhere:** where `netagent.service` starts NetAgent
  from another directory than `~/netagent` of the NFA service user (also
  through a drop-in such as `netagent.service.d/override.conf`, or with a
  unit a package installed outside `/etc/systemd/system`), the step
  says what the service runs and neither installs nor removes anything: that
  NetAgent is updated and removed where it is installed.
- **Remove service:** stops and disables the service and removes its unit.
  NetAgent's directory, reports and `/etc/netagent` are kept.
- **A git checkout:** where `~/netagent` is a checkout, NetAgent is updated
  by git (its own Update). The step shows it as one and takes no archive:
  files copied over a checkout would be changes its update refuses to pull over.
- **Docker:** the same step. The container starts NetAgent itself, keeps it in
  the volume on `/home/nfa/netagent`, and its web UI needs port 8787 published;
  see [NetAgent](DOCKER.md#netagent) in the Docker guide. An image that has no
  service for it yet says that it cannot run NetAgent.

### Uninstall NFA (Danger Zone)

Uninstall is deliberately **not** a numbered wizard step. It appears in a
separate Danger Zone below the steps because a successful uninstall removes the
NFA nginx route, Setup API and web files; there is no next page for the
wizard to open. Losing the Setup connection after the detached uninstall has
started is therefore expected.

The web flow is available only for a native Linux installation. A Docker
container cannot remove its own host container, image or volumes, so Docker
deployments show a note to remove it on the host instead
of running the native uninstaller. The native uninstaller stops only the
processes of its own host: an NFA container on the same host keeps running.

Before the destructive action, Setup shows a side-effect-free dry-run. To start the real
operation, an admin must tick the acknowledgements below it and type `UNINSTALL` exactly.
**Permanently uninstall NFA** then starts it at once, without another question. This
uninstall API accepts only the root-owned gateway's fixed
`preview`, `start`, and `status` operations; uninstall options are bounded JSON
rather than caller-selected executable paths or command-line arguments.
The default **Keep selected Setup configuration and file-based history** maps to
`uninstall.sh --keep-data`.
It first copies the retained items into
`$NFA_INSTALL_DIR/uninstall-kept-data/`, then removes their former live/web
locations. The retained set is exactly:

- Setup configuration: `devices.yaml`, `tracking.yaml`, `bmc.yaml`, `notifications.yaml`, `topology.dot`,
  `topology_config.yaml`, and `display-aliases.json`;
- runtime data: `monitor-results/`, `lldp-results/`, and `alert-states/`;
- history: collected `configs/`, the archive of LLDP problems `hstr/`, and the web
  `monitor-results/` tree.

It does not retain `/etc/nfa.conf`, NFA users/sessions,
generated/provisioning files, `assets.ini`, or files of your own in `~/nfa`:
copy those first. Collector SSH keys in the
service user's `~/.ssh/` are outside the managed uninstall targets and remain
on disk regardless of this checkbox. Timestamped `~/nfa-backup-*` snapshots
and data in separately configured Ansible/project directories are likewise
outside the uninstall targets. An uninstall that ended as incomplete can be
started again: what its first run has kept stays. The native telemetry stack
is stopped with its Compose volumes removed even when selected data is kept.

Of the server these stay, and the uninstaller names them: images (`.bin`, `.img`, `.iso`) in the web folder that were
not uploaded in NFA, the packages, and an Apache that was stopped for NFA, with the two commands that bring it back.
A program that NFA had put aside in `/usr/local/bin` gets its name back. The DHCP configuration
(`/etc/dhcp/dhcpd.conf`, `dhcpd.hosts`) and a DHCP server that runs stay as well, with a line that says so. Not named
are the rights that NFA was given: the access list with which `www-data` may enter the home of the account, `/var/www`
with the mode 775 and its `.gitconfig`, and in an Ansible project the access lists, the setting `core.sharedRepository`
and the hooks `post-merge` and `post-checkout`, which do nothing without NFA.

An uninstall does not log in to the switches. What NFA has put there stays: its key in
`~/.ssh/authorized_keys` of the account (and in NVUE, as `nfa`, where the ZTP script added it), the
rule `/etc/sudoers.d/10_nfa_collector`, `10_ACCOUNT` or `10_cumulus` that lets this account use
`sudo` without a password, the marks `/etc/nfa-*`, the files of Base Config, and the telemetry
settings. Remove them with the tool of your site, the key and the rule at least.

The advanced **Remove the `NFA_SRC` source checkout** option is independent
of the data choice and is off by default. When explicitly selected, the
dry-run shows the exact path plus its Git/working-tree state; the real uninstall
then removes that checkout, including Git history, committed files, local
changes and untracked files. Recursive removal is authorized by a root-owned
source identity written by the installer and is refused if the path, inode,
ownership, source layout or safety boundaries no longer match. In particular,
the checkout must be a strict child of the NFA service user's home and must
not overlap the home itself, the live install/web trees or configured external
project directories.

Normal native uninstall also removes NFA's dedicated transient/runtime
directories, including the service user's `~/.nfa-state/`, `/var/lib/nfa/`
and `/var/log/nfa/`, plus `/tmp/ansible-{www,tmp,cache}` of earlier versions
and known NFA lock/state files under `/run` and `/tmp`. Shared parent directories are not recursively removed. This
cleanup is separate from the retained-data copy described above and never
includes `~/.ssh/`, `~/nfa-backup-*` or external Ansible/project data.

Optional package-removal controls are off by default and affect the whole
host, not just NFA: removing DHCP deletes the ISC DHCP configuration and
leases, removing nginx also removes fcgiwrap, and removing Docker purges the
Docker/containerd packages plus all data under `/var/lib/docker` and
`/var/lib/containerd`. Review the dry-run carefully before enabling any of
them. The partial-tree override (`--force-partial`) is intentionally not
exposed by the web UI.

The CLI and web flow execute the same `uninstall.sh` cleanup engine. Use a
dry-run first; interactive CLI confirmation also requires the exact word
`UNINSTALL`. To remove all NFA-owned data including the verified source
checkout, or to additionally purge the explicitly selected host-wide
dependencies, use:

```bash
./uninstall.sh --dry-run --remove-source
./uninstall.sh --yes --remove-source

# Also purge host-wide nginx/fcgiwrap, DHCP and Docker packages/data:
./uninstall.sh --yes --remove-source --remove-nginx --remove-dhcp --remove-docker
```

The host-wide flags remain independent and off by default because those
services and their data may be shared by workloads unrelated to NFA.

## [03c] IPv6 support

NFA supports IPv6 for switch management connections, monitoring, discovery,
manual Base Config deployment and OS upgrades of existing switches.
IPv4 and IPv6 devices use the same inventory, pages and collection workflows.
The collector must already have IPv6 connectivity to each target, working SSH
credentials and the usual switch-side permissions. For Docker, connectivity
and interface names must be valid **inside the NFA container**. NFA does not
configure the collector's IPv6 addresses or routes automatically.

### What is supported

| Area | Supported behavior |
|---|---|
| **Inventory** | Mix IPv4, global/ULA IPv6 and scoped link-local IPv6 in `devices.yaml`; add/edit IPv6 bindings and import/export CSV under **Provision → Inventory**. |
| **Connections and monitoring** | Connect to switches over IPv6 for SSH-based collection and use the existing monitoring reports. Assets retains the selected IPv6 management address. BMC MAC/port comparison can use an IPv6-managed switch. |
| **Console and Commands** | Open inventory devices in Console and run supported diagnostic commands from Commands or Device Details over IPv6. |
| **Discover** | Scan explicit addresses, bounded ranges or small CIDRs using ICMPv6, TCP/22, SSH and local NDP observations. |
| **Base Config** | Explicitly deploy the standard files to IPv6 inventory devices over SSH/SCP. Generated NVUE configurations can also be deployed explicitly over SSH. |
| **Upgrade** | Precheck, upgrade and track switches with static IPv6 management saved in NVUE, including optional Base Config deployment after version verification. The download server can use IPv4, DNS or global/ULA IPv6. |
| **Address matching** | Normalize equivalent IPv6 spellings, reject duplicate management addresses and sort addresses numerically. Interface scopes remain part of link-local identity. |
| **DHCP separation** | IPv6 bindings always have DHCP disabled. Adding or editing only IPv6 monitoring records leaves unchanged IPv4 reservations and the DHCP service untouched. |

### Example: mixed IPv4/IPv6 devices.yaml

Edit `devices.yaml` directly or through **Setup → Inventory**. Use one selected
management address per hostname and quote IPv6 YAML keys:

```yaml
defaults:
  username: cumulus

devices:
  192.0.2.10: OOB-V4 @oob
  "2001:db8:100::11": OOB-V6 @oob
  "fd12:3456:789a::12": OOB-ULA @oob
  "fe80::13%eth0": OOB-LOCAL @oob
  "2001:db8:100::14":
    hostname: OOB-ADMIN
    username: admin
    role: oob
```

Replace these example addresses and hostnames with your network values. Enter
the address itself, without URL brackets (`[ ]`) or a subnet prefix. For
example, `2001:0db8:0100:0:0:0:0:11` and `2001:db8:100::11` identify the same
address and cannot be assigned to separate inventory devices.

For a link-local address, `%eth0` identifies the **collector's local interface**,
not the switch's interface. Replace it with the interface that reaches that
link, such as `%enp1s0`. Bare `fe80::13` is rejected because its link is ambiguous.
`fe80::13%eth0` and `fe80::13%eth1` remain separate targets.

### Example: add or import IPv6 Inventory bindings

In **Provision → Inventory**, use **Add Binding** or **Bulk Import**, then
**Save** to update the inventory and `devices.yaml`. Bulk Import accepts the
existing CSV column order:

```csv
Hostname,MAC,IP,Serial,Role
OOB-V6,02:00:00:00:00:11,2001:db8:100::11,SN0011,oob
OOB-ULA,-,fd12:3456:789a::12,,oob
OOB-LOCAL,-,fe80::13%eth0,,oob
```

Use `-` or an empty field for what is unknown: a device that is already there
keeps its value. The file of **Download CSV**, with all seven headings, sets
every column instead, so an empty field or `-` in it clears the value. An IPv6 management
record can be monitored without a MAC; supplying a MAC does not enable DHCP.
An unscanned or unreachable IPv6 record remains monitorable, while an explicitly
commented record stays planned. CSV export preserves IPv6 addresses and
sorts IPv4/IPv6 records numerically.

### Example: discover IPv6 switches

Open **Provision → Discover**, enter the **Discovery Range**, save the settings
and click **Scan**. Accepted inputs include:

| Input | Targets |
|---|---|
| `2001:db8:100::11` | One IPv6 address. |
| `2001:db8:100::10-2001:db8:100::20` | An inclusive range with complete start/end addresses. |
| `2001:db8:200::/126` | Three host addresses: `2001:db8:200::1` through `2001:db8:200::3`. |
| `fe80::13%eth0` | One link-local target on the collector's `eth0` interface. |
| `192.0.2.10-192.0.2.20,2001:db8:100::11,fd12:3456:789a::12` | A mixed IPv4/IPv6 scan. |

At most **1500 expanded targets** are accepted per scan, checked before address
enumeration and overlap removal. Use specific addresses or narrow ranges;
`2001:db8:100::/64` is rejected. Range endpoints must have the same address
family and interface scope. Unspecified and multicast targets are rejected.

NDP supplies neighbor observations on the local link; routed switches may have
no local NDP entry. A stale or static NDP entry alone does not prove a device is
online. ICMPv6, TCP/22 and SSH provide additional reachability evidence.

For devices authenticated over SSH, **Export to devices.yaml** can add discovery
results to Inventory. A valid hostname learned over SSH is used for a new IPv6
device. When identity matches an existing device, export retains its saved
management address; discovering IPv6 does not automatically replace its IPv4
address. Conflicting identities sharing a hostname block export for correction.
IPv6 discovery never runs the automatic Base Config, ZTP-disable or hostname
assignment actions, even when those toggles are enabled for IPv4 devices.

### Example: Console and IPv6 diagnostic commands

Select the device by hostname in **Console**, **Commands** or **Device Details**;
NFA uses its configured management address. The diagnostic command runner
accepts read-only commands such as:

```text
ip -6 addr show
ip -6 route show
ip -6 route get 2001:db8:100::11
ip -6 neigh show
```

These commands inspect IPv6 state on the selected switch. Dedicated IPv6
Routes/Tracepath analysis is a separate capability, listed below.

### Example: deploy Base Config over IPv6

Save the device in Inventory with its IPv6 management address and a known
**MAC or serial number**, such as the `OOB-V6` CSV row above. Deployment checks
the current inventory and verifies the remote device's identity before changing
files; an address alone is not sufficient authorization.

Open **Provision → Base Config**, select the IPv6 switches and click **Deploy**.
IPv4 and IPv6 targets can be selected together. Global/ULA addresses and scoped
link-local targets such as `fe80::13%eth0` use the same file manifest and
per-device progress table. SSH/SCP handles the IPv6 address formatting.

For generated NVUE configurations, upload `<hostname>.yaml` or `<hostname>.yml`
under **ZTP → Generated Configs**, refresh discovery to verify the device identity
and explicitly deploy the matching configuration. For IPv6 targets, NFA sends
the file through SSH, then runs NVUE replace/apply/save. No HTTP download server
is required for this transfer. These are manual actions; IPv6 discovery still
does not run automatic post-provision deployment.

### Example: upgrade an existing switch over IPv6

Upload the Cumulus image and save a supported post-install script with the
matching target version and SSH public key in the **ZTP** tab, as for an IPv4
upgrade. NFA uses its saved access settings to generate a separate upgrade
hook. This hook restores SSH access locally; it does not fetch serial mappings,
apply generated NVUE configurations or reinstall the OS. The full new-device
ZTP script stays unchanged.

In **Provision → Upgrade**, select the image, IPv6 inventory devices and batch
size. The **Image Server IP** field starts with the saved ZTP/detected server,
but can be edited for this upgrade. Enter an address or hostname, not a full URL:

| Server input | Example image URL built by NFA |
|---|---|
| `2001:db8:100::250` | `http://[2001:db8:100::250]/cumulus-linux-5.14.0-mlx-amd64.bin` |
| `[2001:db8:100::250]:8080` | `http://[2001:db8:100::250]:8080/cumulus-linux-5.14.0-mlx-amd64.bin` |
| `images.example.net:8080` | `http://images.example.net:8080/cumulus-linux-5.14.0-mlx-amd64.bin` |

Use your actual image name and a server that serves both the selected image and
NFA's job-specific post-install script. An IPv6 port requires brackets.
The override applies only to this upgrade job; it does not change the
saved site-wide ZTP script or DHCP settings. The packaged web server listens on
IPv6 when available; Docker networking and any published ports must also expose
that listener to the switches.

Run **Precheck**, review the results, then start the upgrade. NFA checks image
HTTP access from each switch and checks both image and post-install script
access again before installation. The IPv6 recovery check compares the actual
SSH address with the saved interface, prefix and VRF, and checks for a saved
connected or static return path to the collector. An unsupported or missing
recovery path blocks installation with a reason in the device row.

Precheck is read-only. It refuses a switch with a release before Cumulus Linux
5.8, whose `onie-install` cannot take the configuration along (`-t`).
It refuses a step down to an older release, 5.14 to 5.9 or 5.15 to 5.14: NVUE
there refuses the saved configuration as a whole for one name that it does not
know, and the switch would come back without it. Install such a release by hand,
with a configuration that was written for it.
It refuses a switch that is configured by files as well: the installer takes
the configuration of NVUE along and nothing else, and every switch from 5.9 on
has one, with `eth0` by DHCP in it. Such files are `/etc/network/interfaces`,
or one that it sources, with another interface than `eth0` or an address of its
own, and `/etc/frr/frr.conf` with routing that NVUE does not know; also one of
NVUE that somebody has changed since. Bring the configuration into NVUE, or
install the release with the tool that writes those files. A file in
`interfaces.d` beside a configuration of NVUE is named in the row and is not
taken along.
The install worker downloads the image and ZTP hook
to a private directory under `/var/tmp` on each switch. `onie-install` makes a
copy in `/tmp` and moves it to `/var/lib/cumulus`. The worker stops before it
installs anything when there is no room for all of them: where `/var` is a file
system of its own, twice the image there and once in `/`. With SecureBoot, up
to Cumulus Linux 5.17, the installer needs room for three more in `/var/tmp`
to check the signature.
The worker checks both SHA-256 digests against the approved job, then
passes those local files to `onie-install`. A mismatch stops the installation.
The HTTP aliases used by ONIE fallback discovery remain available.

At launch, NFA saves NVUE and repeats the recovery
validation. It stages a checksum-verified copy of the approved IPv6 startup
configuration for `onie-install`, then tracks reboot, installed version and
optional Base Config deployment. Job state survives NFA service/container
restarts.

An upgrade that ends without a confirmed result, such as a switch that never
came back before the 60-minute timeout, reserves only that switch. The
**Upgrade** tab lists it with the reason. A new upgrade, a deployment, a ZTP
serial mapping or generated config change of this switch, and deleting the
image it was given are refused for 24 hours, because its installation may still
be running. Check the switch or its console, then select **Checked, release**
to lift the reservation at once, for example to replace the hardware. The
other switches can be upgraded and deployed as usual; note that ONIE fallback
discovery on the reserved switch finds the image of the newest upgrade.

For this upgrade path, the management IPv6 address must be **static and saved
in NVUE**, together with its prefix, interface/VRF and required return route.
NFA passes the saved configuration to `onie-install -t` so the new OS can
restore it. No DHCPv6 server or full new-device ZTP workflow is required for
this static-address path. An address in `devices.yaml` alone does not configure
the switch. Temporary Linux addresses and configurations maintained outside
NVUE are not covered by this preservation path.

The image and hook are staged before reboot. The upgrade hook needs no network
downloads after boot and does not replace the restored NVUE configuration. Where
that still has the password of the factory, NVUE is told the one of Quick Settings.
Automated tests use simulated device responses; recovery through a real OS
reinstall still needs validation on the target switch/OS combination.

### IPv6 features not yet supported

| Feature | Current boundary |
|---|---|
| **DHCPv6 and ZTP** | No IPv6 address allocation or automated new-device provisioning. |
| **Upgrade with dynamic or external IPv6 configuration** | The recovery check requires static management settings saved in NVUE. DHCPv6/SLAAC-only addressing, runtime-only addresses and separately maintained Linux network files are not supported by this upgrade path. |
| **Link-local HTTP download servers** | Upgrade image/hook servers require a global/ULA IPv6 address, IPv4 address or DNS name. Interface scopes cannot be shared across collector, switch and boot environment. Scoped link-local SSH targets remain supported. |
| **IPv6 route/path analysis** | Dedicated Routes/Tracepath analysis for IPv6 networks is not included in this stage. |
| **Inbound IPv6 telemetry** | IPv6 listeners for receiving streaming telemetry are not included in this stage. |
| **Automatic IPv4/IPv6 failover** | One management address is selected per device; NFA does not retry another address family automatically. |

## [04] cron jobs (auto setup)

NFA owns a single `/etc/cron.d/nfa` file. The default native-install
schedule is:

| Schedule | Job | Purpose |
|----------|-----|---------|
| `*/10 * * * *` | `nfa` | complete monitoring pipeline and alert evaluation |
| `0 */12 * * *` | `get-conf` | configuration backup |
| `* * * * *` | `nfa-trigger` | singleton daemon for web refresh requests |
| `* * * * *` | `nfa-provision-scheduler` | discovery scheduling and upgrade resume |
| `* * * * *` + 30s | `fabric-scan.sh` | cached topology/search data; delayed so the full collector has lock priority |
| `0 0 * * *` | Git auto-commit | daily configuration-history commit |
| `33 3 * * *` | `fabric-scan-cron.sh` | optional Ansible diff check when Ansible is configured |

`NFA_CRON` and `GETCONF_CRON` can override the first two schedules. Docker installs run the
same jobs without the daily Git commit; the nightly Ansible diff is there when the Ansible
directory has a `playbooks/` folder at the start of the container.

A report is treated as current for 30 minutes after its collection finished.
When the pipeline runs less often than every 15 minutes the window is two
collection periods instead (60 minutes for `*/30 * * * *`), so the dashboard
does not go to N/A while the next report is still being collected.
`MONITOR_DATA_MAX_AGE_MINUTES` in `/etc/nfa.conf` sets the window explicitly.
Past it, the dashboard shows when the last collection finished and how old
it is. During an upgrade, only legacy entries that invoke
recognized NFA command paths or backup patterns are removed from
`/etc/crontab`.

Scheduled full collectors wait up to five minutes for an active cache-only
Fabric Scan, and so does **Run NFA**, while runs from a shell remain non-blocking. If an
older full collector publishes during that wait, the queued schedule is
discarded instead of starting a back-to-back duplicate generation.

Ask-AI analysis is not a separate fixed-time cron entry. After a full
generation and its Fabric Scan publish successfully, `nfa` launches
`nfa-ai-analyze --if-due` in the background. Attempts are throttled to at
most one per hour by default; a recent manual Analyze report also suppresses
an immediate duplicate autonomous call.

A standalone scheduled Fabric Scan uses the same global pipeline lock and
exits `75` without waiting when a full collection owns it. The Fabric Scan
invoked inside `nfa` inherits the already-held lock and runs sequentially
after report publication.

The `nfa-trigger` daemon processes token-specific LLDP validation and Assets
refresh jobs, full or page-scoped monitoring analysis, configuration
collection requests, and the separate on-demand transceiver firmware scan.
A failed LLDP or Assets request remains pending and uses bounded exponential retry; a failed
analysis or configuration request is given up after three tries. The request of each
analysis page waits on its own, so a click on one page does not replace the request of another. While
another collection holds the pipeline lock, the daemon asks again every three
seconds. Transceiver scans use their own lock and minimum interval.

### what NFA does on a switch

NFA has no agent there. It logs in by SSH with its key and runs commands. By itself it only reads (but for the empty folders
`/tmp/ztp-home-*` of NFA 0.1.66 to 0.1.82, which Discover takes away once):

| When | Logins | What |
|---|---|---|
| each collection, every 10 minutes | 3 | Assets: serial number and model (`dmidecode`), release, uptime. LLDP: `lldpctl`, state, speed, FEC, MTU and VLANs of the ports, and what the switch does otherwise than its own files say (interfaces, virtual gateways, MLAG, its name, firewall rules, routes, FRR, files of NVUE, `nv config diff`), and whether `cumulus` still has the password of the factory (`/etc/shadow`, read on the switch alone). Monitor: tables of FRR (`vtysh`), the counters of each port (`nv show interface PORT counters qos`), the modules (`ethtool -m`), `l1-show`, sensors, the journal of the last three hours |
| Fabric Scan, every 5 minutes and after a collection | 1 | MAC, ARP and route tables, without `sudo` |
| every 12 hours | 2 | the saved configuration, `/etc/nvue.d/startup.yaml` and `nv config show -o commands` |
| Discover, every 5 minutes where it has a range | 1, and a connection to port 22 | serial number, MAC address, name, and the marks that NFA has left |
| a BGP update storm | 1 | the BGP table of one of the switches, four times within ten seconds |
| a critical finding, where Ask-AI is set up | 1 | two reading commands on up to three switches, once an hour at most |

The programs that need root run with `sudo -n`, some 40 calls in each collection, one of them for all
modules together (`sh /tmp/nfa-monitor.*/optical.sh` in `auth.log`). What the switch notes about that is more than what NFA asks: a leaf with 20 ports
writes about 1,300 lines into its journal, 500 to 600 each by NVUE and by the audit of Cumulus Linux.
Nearly all of them come from the question for each port: a longer schedule or `SKIP_PFC_ECN=true` makes
them fewer. Where TACACS+ accounts for every program that an account starts, a collection with another
account than `cumulus` is several thousand records for each switch.

Changes are made by these only, and only on the switches that somebody has chosen: Provision (ZTP, Scan,
Base Config, Set hostname, Re-deploy, Upgrade), Setup → SSH, Telemetry, Fabric Deploy, the Console, and
Delete of old `cl-support` bundles. Commands, Device Details and Ask-AI take commands that read.

What stays on a switch:

- the key in `~/.ssh/authorized_keys`, and in NVUE as `nfa` where the ZTP script has added it
- the rule `/etc/sudoers.d/10_nfa_collector`, `10_ACCOUNT` or `10_cumulus`: `sudo` without a password
- after Base Config its files, those that it replaced as `FILE.before-nfa`, and the marks `/etc/nfa-*`
- telemetry settings until **Disable**, and `cl-support` bundles in `/var/support` until somebody deletes them

Captures and logs that a page has started lie in `/tmp` until it is closed, or until the next one starts
an hour later. The folder of a collection, `/tmp/nfa-monitor.*`, goes with its end.

## [05] update

Install NFA on a separate host if LLDPq is already installed natively. Both products manage the host's nginx web root and provisioning services. For a Docker bridge deployment on a shared host, use separate volumes and set `NFA_PORT` to a free host port. Host-network provisioning requires a separate host if these services are already running.

`install.sh` handles both fresh install and updates automatically. It detects existing installations and runs in update mode:

```
cd nfa-src
git pull                    # get latest code
./install.sh                # auto-detects: fresh install or update
```

A system administrator can update a native installation owned by a separate
service account. From a trusted copy of the desired release owned by the
administrator or root, check the version and run:

```bash
cat VERSION
sudo -H ./install.sh --admin-update --backup
```

The check includes the checkout's parent directories. An ordinary account of
Ubuntu makes files that its group may write (`umask` 0002), and such a clone is
refused: `chmod -R go-w nfa-src` puts it right when nobody else could change it.
If the check reports a shared parent such as `/home`, create a private release
directory under a root-controlled path and clone the release there as the
operator. For example:

```bash
(
  set -e
  umask 022
  release_dir=$(sudo mktemp -d /opt/nfa-admin.XXXXXXXX)
  sudo chown "$(id -u):$(id -g)" "$release_dir"
  git clone https://github.com/aliaydemir/nfa-src.git "$release_dir/src"
  cd "$release_dir/src"
  cat VERSION
  pwd
)
```

From the printed directory, select the intended release and run the update
command above. The runtime's filesystem must also have a root-controlled
parent directory for the rollback snapshot.

`--admin-update` uses the account, runtime directory and web root recorded
in `/etc/nfa.conf` and verifies them against the installed, root-owned
`nfa-recovery.service`. A missing registration or a mismatch stops the
update. The service account keeps its existing privileges. Cron and systemd
continue to use that account, and future web updates keep their registered
source checkout. The optional `--backup` saves the service account's SSH keys
and the scoped snapshot described below in a private directory under
`/var/backups/`. The installer prints its exact path. Use `-y` to skip prompts.

An update does not interrupt a job that is changing switches. While a deploy,
diff, generate or device upgrade is running, the installer waits up to ten
minutes with the web UI still up. If the job takes longer, it stops without
changing the installation; run it again when the job has finished.
`NFA_UPDATE_LOCK_TIMEOUT` sets another limit in seconds. A running AI analysis
or answer is waited for just as long with the web UI up. If it takes longer,
the installer stops the web UI and waits once more as long; if it has not
ended by then, the web UI comes back and the update is not started.
Settings saved while the installer waits are kept.

Runtime monitoring data and user configuration are preserved automatically.
Every update also creates a temporary same-filesystem rollback snapshot of the
previous runtime plus critical system configuration. If a later DHCP, service
or cron step fails, the installer restores that snapshot automatically. It is
deleted after a successful update. A root-owned transaction marker and boot
recovery service cover SIGKILL, reboot and power-loss interruptions that cannot
run the installer's normal EXIT handler.

A lost SSH connection, Ctrl-C or a stopped service while the update runs has
the same effect: the previous version comes back, a few seconds later. What the
installer still had to say is then in `/tmp/nfa-update-cut-off.*`.

Before replacing Provision code, the updater also reconciles expired upgrade
records left by older NFA releases. It takes the scheduler/job locks, verifies
the current inventory and device identity, and uses read-only SSH evidence
(running ONIE process, installed version and deployment markers) before making
an old record terminal. The byte-exact original JSON is retained beside the
job as a timestamped backup. A recent, running, unreachable, malformed or
otherwise ambiguous upgrade still stops the update safely. Docker startup uses
the same check and promotes the previous release's fully validated resumable
job format to the current schema so an interrupted job can continue.
Recently completed pre-schema records are not delayed solely by a fixed safety
timer: the updater applies the same read-only live proof and converts a stale
timeout result when the target version and deployment markers are already
verified.

An optional, scoped recovery snapshot can be requested with
`./install.sh --backup` and is created at
`~/nfa-backup-YYYY-MM-DD_HH-MM-SS/`. A `COMPLETE` marker is written only
after every requested copy succeeds. Configuration and keys are copied while NFA runs, the
monitoring data after the web UI was stopped; a copy that fails ends the update and brings
NFA back as it was.

This directory is not a complete bare-metal image and cannot be uploaded to
the Setup portable-import form. It excludes `/var/lib/nfa` sessions, private
Ask-AI state, and refresh/provision/upgrade job state. It does include
sensitive material such as `/etc/nfa.conf`, password hashes, notification
webhooks, and SSH private keys; store it with restricted access.

### what gets backed up & preserved:
- **config files**: devices.yaml, tracking.yaml, bmc.yaml, notifications.yaml, topology.dot, topology_config.yaml, commands
- **monitoring data**: assets.ini, monitor-results/, lldp-results/, alert-states/
- **system configs**: /etc/nfa.conf, /etc/nfa-users.conf
- **DHCP configs**: /etc/dhcp/dhcpd.conf, /etc/dhcp/dhcpd.hosts
- **provisioning state**: DHCP leases, ZTP/serial/display-alias settings,
  generated NVUE configs, uploaded OS images and ONIE aliases
- **SSH keys**: ~/.ssh/id_*
- **git history**: .git/ (config change tracking)

Files of your own in `~/nfa` stay as well; they are not part of the backup. A
file that comes with NFA is replaced, so keep a changed copy of one under
another name. Do not use the names NFA has for files of its own there:
`test_*.py`, `test_*.mjs`, `*.lock` and `*.pid` are removed, and so are
hidden working files such as `.assets-run.*`. An
administrator's update (`--admin-update`) copies your files with the rights of
the service account, so they belong to that account afterwards.

Use `./install.sh --help` for all options. Use `./install.sh -y` for non-interactive mode (CI/scripts).
If a native installation or update exits with code 69 after reporting that
the files were installed, the authentication API failed its final health
check on three attempts. The new files remain installed. Check nginx and
fcgiwrap using the commands in the installer log before retrying.

If `/etc/dhcp/dhcpd.conf` already exists and was not generated by NFA, the
installer preserves it—even with `-y`. To replace it deliberately, use
`./install.sh --replace-dhcp-config`; the replacement requires a successful
`dhcpd -t` validation (and is refused if the validator is unavailable), then
the original is saved beside it as a timestamped
`.pre-nfa-*.bak` file before activation.

A freshly rendered `dhcpd.conf` holds one pool, `Pool-1`, with a default ZTP
provision URL. Further pools are added from
[Provision → DHCP Server](#dhcp-server-tab), which also documents the marker
comments, the legacy `shared-network` unwrapping and the per-pool ZTP options.

The uninstaller can clean known system components from a partial installation
without recursively deleting an unrecognized install directory. After
verifying that guarded path manually, `./uninstall.sh --force-partial` also
removes the remaining partial tree.

### what each release changed

[CHANGELOG.md](CHANGELOG.md) has the notes of every release, the newest on top. Read those between
your version and the new one before an update.

## [06] dependency management

`install.sh` checks and installs nginx, fcgiwrap, ISC DHCP components and the
other native runtime dependencies. The fabric/Ansible backends require the OS
packages `python3-yaml` (PyYAML), `python3-ruamel.yaml`, and
`python3-requests`; the installer deliberately uses distro packages rather
than `pip --user`.

Native installation configures twelve CGI workers through
`/etc/systemd/system/fcgiwrap.service.d/nfa-workers.conf`, so a slow request
does not occupy the sole web API worker. Uninstall removes this NFA-specific
override. An update writes this file, `/etc/logrotate.d/nfa` and `/etc/tmux.conf` again:
another number of workers belongs into a second file there, such as `zz-local.conf`, and
settings of tmux into `~/.tmux.conf`. Fabric edits and Ansible jobs share a lock and return a busy response
when another operation owns the inventory.

On an air-gapped host, install those packages and the standard runtime
dependencies from the local OS repository before running the installation or the
offline update. The offline updater does not contact apt, pip, or GitHub.

The installer downloads the editor of the Fabric Editor page (Monaco). Without
internet NFA is installed without it, and that page says so. Take it to the server;
updates keep it:

```bash
# on a computer with internet
curl -fLO https://registry.npmjs.org/monaco-editor/-/monaco-editor-0.45.0.tgz

# on the NFA server, in the folder with the file
mkdir monaco && tar -xzf monaco-editor-0.45.0.tgz -C monaco --strip-components=1
sudo mkdir -p /var/www/html/monaco && sudo cp -r monaco/min/vs /var/www/html/monaco/
sudo chown -R "$USER:www-data" /var/www/html/monaco
sudo chmod -R a+rX /var/www/html/monaco
```

## [07] disk usage

Disk growth depends strongly on fabric size, polling interval and enabled
analyzers; do not assume one fixed MB/day value. There is no global job that
deletes every `monitor-results/` artifact after 24 hours. Retention is owned by
each analyzer: for example BGP keeps bounded counter-only snapshots, flap and
PFC/ECN prune time-windowed history, while current HTML reports remain until a
new generation replaces them.

```
~/nfa/monitor-results/     # analysis reports, current data and bounded histories
~/nfa/lldp-results/        # LLDP topology data + observed-neighbor sidecar
/var/www/html/configs/        # varies  device config backups (get-conf)
/var/www/html/hstr/          # ~5MB    archive of LLDP problems (30 days)
```

PFC/ECN history is stored as per-device JSON shards under
`monitor-results/pfc-ecn-history/` (24 hours, bounded samples per port);
upgrades migrate the legacy monolithic history automatically. Large analyzer
JSON files can carry `.sha256` sidecars so validation proves the exact bytes
without re-parsing hundreds of MB; a missing/mismatched sidecar falls back to
the full JSON parse.

The optical, BER and PFC/ECN histories are most of the results of a large
fabric: about 4 GB with 570 switches. When `~/nfa` and the web root are on one
filesystem, a run links them instead of copying them, so they take their space
once and are written once.

Before a full monitor run spends time collecting, it estimates the temporary
space needed to stage a rollback-safe web publication. Insufficient space
marks the pipeline stale with a `disk_full:` reason and preserves the
last-known-good reports. **Setup → Maintenance** reports current usage and
safely removes only completed update backups.

## [08] ssh setup

### web UI (recommended — works in Docker too)

1. Login as admin → go to **Assets** page
2. Click the orange **SSH Setup** button
3. Select the devices (none is selected when the window opens) and enter their password
4. Click **Run Setup** — generates SSH key (if missing) + distributes to the selected devices + configures sudo
5. Results shown per device. Failed devices can be retried with a different password.

A wrong password is a failed login on each switch, and where one server checks it for all of them
(RADIUS, TACACS+, LDAP) many at once lock the account. So NFA tries it on one switch at a time
until one takes it, and after two refusals on no other one: those are `Not tried`. Select the
switches that have this password, or correct it. Each click asks them in another order, so that two
with a password of their own hold up the others once and not for good. `send-key.sh` does the same.

NFA uses the key of the account it was installed with, `~/.ssh/id_ed25519` or
`~/.ssh/id_rsa`, and makes one where there is none. It cannot use a key with a
passphrase: remove that with `ssh-keygen -p`, or install NFA with an account of
its own.

### CLI (bare metal install)

```
cd ~/nfa && ./send-key.sh             # distributes SSH key + sets up passwordless sudo
cd ~/nfa && ./send-key.sh --no-sudo   # key distribution only
cd ~/nfa && ./send-key.sh --sudo-only # sudo setup only
cd ~/nfa && ./send-key.sh -p "pass"   # non-interactive mode
```

## [09] cli tools

Inventory-aware tools default to `devices.yaml`; `pping` can also target one
IPv4 address or an explicit IPv4 range directly.

Use the account NFA was installed with: it has the key for the switches.
`nfa` and `get-conf` started by root, as in `sudo nfa`, go on as that account.

`pping -v <vrf>` pings from that VRF: with the Cumulus `vrf` command where it
exists, otherwise through `ip vrf exec <vrf>`, directly as root or with
`sudo -n` for another user (passwordless sudo). When the VRF cannot be
entered, no host is pinged and `pping` ends with exit status 1 and one line:
`Error: cannot ping in VRF '<vrf>': no 'vrf' command, and 'ip vrf exec <vrf>' failed (unknown VRF, or root is needed)`.
In the Docker image `pping` already runs inside the management VRF, so
`-v mgmt` is not needed there; a bridge-network container does not see the
host's VRFs, and `-v mgmt` ends in that error.

```bash
# parallel ping
pping                              # ping all devices from devices.yaml
pping 192.168.1.10                 # ping one IP directly
pping 192.168.1.10 192.168.1.200   # ping an explicit same-/24 range
pping -r spine                     # ping only @spine devices
pping -r leaf -v mgmt              # ping @leaf via mgmt VRF
pping --roles                      # list available roles
pping -f /path/to/devices.yaml     # use custom devices.yaml
pping -h                           # show help

# send commands to devices
send-cmd                           # run commands from ~/nfa/commands file
send-cmd -c "nv show system"       # run single command on all devices
send-cmd -c "uptime" -c "hostname" # run multiple commands
send-cmd -r spine -c "uptime"      # run only on @spine devices
send-cmd -r leaf -c "nv show mlag" # run only on @leaf devices
send-cmd -f /path/to/devices.yaml -c "uptime"  # use a custom inventory
send-cmd --roles                   # list available roles
send-cmd -e                        # edit commands file
send-cmd -l                        # list commands file
send-cmd -h                        # show help
                                   # both end with status 1 when a switch was not reached

# ssh manager (ncurses UI)
zzh                                # interactive ssh manager
zzh spine                          # filter: show only "spine" in name
zzh @leaf                          # filter by role (from devices.yaml)
zzh -f /path/to/devices.yaml       # use custom devices.yaml
zzh -h                             # show help

# config backup
get-conf                           # backup configs from all devices (quiet: only the reason of a failure)
get-conf -                         # backup configs from all devices and show output
get-conf -h                        # show help

# complete pipeline
nfa                              # assets + outage pre-check + LLDP + monitor + fabric scan + alerts
nfa -                            # same pipeline with visible output
nfa -s                           # skip periodic optical DOM collection
nfa - -s                         # visible output + skip periodic optical DOM collection
nfa -h                           # show help

# direct/scoped monitoring
cd ~/nfa && ./monitor.sh --help
cd ~/nfa && ./monitor.sh --only bgp
cd ~/nfa && ./monitor.sh --only evpn-mh
cd ~/nfa && ./monitor.sh --only duplicate
cd ~/nfa && ./monitor.sh --only flap
cd ~/nfa && ./monitor.sh --only optical
cd ~/nfa && ./monitor.sh --only ber
cd ~/nfa && ./monitor.sh --only pfc-ecn
cd ~/nfa && ./monitor.sh --only hardware
cd ~/nfa && ./monitor.sh --only logs
```

`send-cmd` shows what each command wrote, its errors and an exit status other
than 0 included, or `(no output)`. A switch that took no command is listed at
the end with the reason `ssh` gave. A ping that is not answered does not decide.

**Command safety:** `send-cmd` refuses high-impact commands such as `mlxlink`,
`onie-install`, reboot/shutdown/poweroff, ZTP, and NVUE configuration
apply/replace/save operations by default, also behind `;`, `|`, a path or `bash -c`,
but not in the quotes of another command (`su -c "reboot"`), and not what a `grep`
looks for (`last -x | grep -E "reboot|shutdown"`) or what a command that only reads
is asked about (`last reboot`, `systemctl status ztp`, `nv show system reboot`). Put
`NFA_ALLOW_DANGEROUS_COMMANDS=true` in front of `send-cmd` only for an explicit maintenance window.

A scoped `monitor.sh --only <scope>` run collects and regenerates only the
selected analysis. It uses the same global monitor lock as a full run, leaves
the full-pipeline manifest unchanged, and requires a current inventory plus a
recent successful full-run web baseline.

**Skip optical:** `nfa -s`, `monitor.sh -s`, and `SKIP_OPTICAL=true` skip the
periodic `ethtool -m` DOM collection. The Optical page then says that it was skipped, and its
exports are gone, until the next run with optics. They do not
control transceiver firmware collection.

**Cumulus Linux 5.11.0 to 5.11.4:** optics, PFC/ECN counters and the firmware of
the modules are not read on switches with these releases, because reading a
module can crash `switchd` there. `READ_OPTICS_ON_5_11=true` reads them (see
[Requirements](#requirements-non-docker-install)).

Transceiver firmware collection is a separate admin-only, on-demand `mlxlink`
scan from the **Transceiver** page. It is rate-limited to 30 minutes by
default, with 10 parallel workers and a 300-second SSH timeout by default.
SN2010, SN2100, SN2201, and SN2210 are always skipped for safety; devices with
an unknown model are skipped unless
`TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY=run` is explicitly configured.

The Transceiver table has one row per port, and every breakout sub-port of a
cage (`swpNsM`) reports the same physical module. Module totals count each
module once: **Total Modules**, the per-model firmware distribution behind
**Mixed FW Models** and the `mixed` badge, and the skipped / no-data /
failed coverage badges. The number of port rows is shown next to it
(`Total Modules (N ports)`, `# Total Ports` in the downloaded CSV). A module
is identified by its device and cage (`swpN`) plus its serial number when the
module prints one, so two different serials reported in one cage count as two
modules and modules without a serial are told apart by their cage. An
inventory collected before this change is re-totalled per module by the
Transceiver page and by the Ask-AI summary, which reads
`N modules on M ports`; the public export shows the new totals and the
`module` column after the next transceiver scan.

**L1 BER collection**: `SKIP_L1=false` is the default, so monitoring attempts
to collect `l1-show all -p` data for Physical BER, Effective BER, and PHY
symbol counters.
Set `SKIP_L1=true` only when intentionally trading those fields for a faster
collection cycle. The affected BER columns also show `N/A` when `l1-show` is
unavailable or its collection fails. A port that had a PHY fault keeps its
grade, with the time of the reading beside it, until the next reading, for up
to 24 hours; it does not wait where `l1-show` is skipped or not available.

**Analyzer skip toggles:** `SKIP_DUPLICATE=true`, `SKIP_EVPN_MH=true` and
`SKIP_PFC_ECN=true` disable the corresponding monitor sub-collection and
analyzer the same way `SKIP_OPTICAL` does. `SKIP_CONFIG_DRIFT=true`,
`SKIP_ROUTES=true` and `SKIP_FABRIC_CHECK=true` disable the local-only
analyzers (they collect nothing over SSH, so the toggles only skip the
analysis itself). The run manifest records them under
`skipped`, the cards of the analysis on the
[Fabric dashboard](#02p-fabric-dashboard) read `N/A`, the report page
is replaced by a "skipped" placeholder, and alert summaries say so of optics
and duplicates only. Scoped re-runs (`monitor.sh --only <name>`) refuse a disabled
analyzer with exit code 2. All of these are editable from **Setup → Run
NFA → Collection options**.

To skip predictive analysis on full CLI and scheduled runs, set
`SKIP_PREDICTIVE=true` in `/etc/nfa.conf`, or select **Skip predictive analysis**
under **Setup → Run NFA → Collection options** and click **Save collection options**.
The next run uses the saved setting. Predictive analysis runs by default when the
setting is absent or `false`. An explicit `SKIP_PREDICTIVE=true` on the command
line still skips that run. If you used this prefix in cron, remove it once the
setting is saved to let Setup control future runs.

Predictive reads the per-switch history files, those of a large fabric in one
process for each processor of the server, up to eight. It uses temporary disk
space on the report output filesystem for cross-domain port histories. The OS
releases this space when the analyzer exits. A Predictive-only refresh honors
the domains skipped by the last completed full collection, even if their
private histories are still on disk.

Predictive scores PFC/ECN congestion from the newest sample of a port, whose
rates are its counts divided by the time the counters span. A sample that
spans more than two hours (collections further apart, or a port that was not
read the time before) is an average over that time and is not scored; the
PFC/ECN report still shows what the counters added up to. With collections
more than two hours apart Predictive therefore reports no congestion.

**Pipeline stage skip toggles:** `SKIP_ASSETS`, `SKIP_LLDP`, `SKIP_MONITOR`,
`SKIP_FABRIC_SCAN` and `SKIP_ALERTS` (all `false` by default) skip whole
stages of the scheduled `nfa` pipeline. `SKIP_FABRIC_SCAN` also stops the
one-minute standalone fabric-scan cron; **Run Fabric Scan** on the Search page
still works. `SKIP_ALERTS` silences both the fabric-availability
pre-check and the post-run alert checks. **`SKIP_ASSETS`, `SKIP_LLDP` and
`SKIP_MONITOR` are maintenance switches, not steady-state modes:** while they
are enabled the run publishes under the incomplete-pipeline contract (or not
at all), so dashboard pages go stale, aggregate alert summaries refuse to
send, and autonomous AI reports pause until the stage is re-enabled. The
toggles are orthogonal — skipping monitor does not imply skipping alerts.
**Run NFA** in Setup is the same pipeline and leaves these stages out as well. **Refresh
Assets** and **Run LLDP Check** still work; **Run Analysis** needs a recent complete run.

**Collection consistency and timeout behavior:** each switch's selected
monitoring data is collected through one SSH stream, validated as one complete
marker-delimited bundle, and staged before any per-device artifact is
replaced.

Failure handling depends on the failure type:

- malformed or truncated bundles are not activated. In a full run the device counts as `failed`,
  its older files are removed and the reports come out without it. Only two or more failed
  devices that are over 10 % of the inventory mark the run stale and keep the last reports
- typed category-command failures publish explicit partial/unavailable coverage for that category while complete sections from the same device generation remain usable
- optical DOM port or collection-budget timeouts publish explicit unknown/partial optical coverage instead of silently omitting ports
- during a full run, an SSH attempt that never emits the remote collection
  handshake is recorded as `unavailable` even when ICMP happened to answer;
  old raw measurements are removed from the current generation and an
  explicit **Current collection unavailable** device page is produced. A
  scoped run preserves unrelated prior artifacts
- PFC/ECN port timeouts are represented in the new report as **Collection failed** or **Data missing**; unavailable counters are never shown as zero
- analyzer, validation, or web-publication failures roll analyzer state back and preserve the previous published reports
- a generation-bound `collection_status.json` records every inventory device
  as `current`, `unavailable`, or `failed`; unavailable devices, and failed ones up to that
  share, produce honest partial Hardware/Logs/other coverage without aborting reports for
  reachable devices

The following optional values tune bounded collection:

- `MONITOR_MAX_PARALLEL=100` — concurrent per-device collection workers
- `LLDP_MAX_PARALLEL=100` — concurrent LLDP SSH workers
- `ASSETS_MAX_PARALLEL=100` — concurrent asset-discovery SSH workers
- `GET_CONFIGS_MAX_PARALLEL=100` — concurrent config-backup workers
- `FABRIC_SCAN_MAX_PARALLEL=100` — concurrent workers of the Fabric Scan (the tables of Search)
- `NFA_MONITOR_LOCK_WAIT_SECONDS=300` — full-pipeline lock wait injected by
  cron and by **Run NFA**; runs from a shell default to non-blocking (`0`), and the
  wrapper caps explicit waits at 600 seconds
- `MONITOR_COMMAND_TIMEOUT_SECONDS=20` — timeout for otherwise-unbounded remote category commands (`1..120`)
- `MONITOR_UNREACHABLE_CONNECT_TIMEOUT_SECONDS=10` — environment-only
  shortened monitor SSH
  connect bound after an ICMP failure (still performs the authoritative SSH
  attempt)
- `LLDP_UNREACHABLE_CONNECT_TIMEOUT=10` — environment-only equivalent
  shortened connect bound for `check-lldp.sh`
- `PFC_ECN_MAX_PARALLEL=4` — concurrent per-port NVUE QoS reads on each switch (`1..8`)
- `PFC_ECN_COLLECTION_BUDGET_SECONDS=60` — QoS collection budget per switch
- `PFC_ECN_PORT_TIMEOUT_SECONDS=5` — timeout for one QoS read
- `PFC_ECN_PRIORITY=3` — lossless priority the report reads (`0..7`). Set this to
  the priority your RoCE traffic uses; if the counters are on another priority the
  page reports every port as "Data missing"
- `PFC_ECN_SHARD_MAX_PARALLEL=<cpu-bounded>` — environment-only worker count
  for per-device history shard merge/prune/write (defaults to up to 8)
- `PREDICTIVE_MAX_PARALLEL=<cpu-bounded>` — environment-only worker count for
  reading the port histories in Predictive (defaults to up to 8)
- `OPTICAL_COLLECTION_BUDGET_SECONDS=120` — DOM collection budget per switch
- `OPTICAL_PORT_TIMEOUT_SECONDS=5` — timeout for one DOM read
- `MONITOR_TIMING=true` — emit per-device section timings

Carrier, optical and PFC/ECN collection walk one inventory of physical ports
(`swpN` and breakout sub-ports `swpNsM`). VLAN sub-interfaces such as
`swp6.100` are not part of it; they appear only in the Port Status table of
the device page, with their own description.

Optical collection retries the first timeout in a streak while staying inside
the per-switch budget. Four consecutive full timeouts, or roughly 40 seconds
spent in unsuccessful DOM reads, stop further EEPROM access on that device;
unvisited ports are still emitted as explicit partial/Unknown coverage rather
than disappearing from the report.

The module of a breakout cage is read once per collection cycle. The first
sub-port (`swpNsM`) the sweep reaches reads the EEPROM; the other sub-ports
of that cage, link-down ones included, reuse the result (the dump, no data,
or the timeout) under their own interface name and link state, without
another `ethtool -m` call. A cage therefore counts once towards the
four-timeout streak and the 40-second limit: one module that stops answering
in a 4x or 8x breakout is reported as timed out on each of its sub-ports and
no longer ends DOM collection for the rest of the switch. Because one answer
stands for the whole cage, an immediate error without data (what an empty
cage returns, but also a momentary EEPROM access error) is asked a second
time before the cage is recorded as empty, so an empty breakout cage costs
two `ethtool -m` calls. Sub-ports of a cage that was read before the budget
ran out or the sweep was stopped still show its result; only cages that were
never read are reported as unvisited. A read that the remaining budget cut
below `OPTICAL_PORT_TIMEOUT_SECONDS` is not taken as the module's timeout:
the sub-port that was read reports the timeout, its siblings are reported as
unvisited.

Verbose `nfa -` runs also print one lightweight **Analyzer timings
(parallel)** block with the elapsed time of every analyzer. This is always
measured and does not require `MONITOR_TIMING`; normal `nfa` runs remain
quiet. `MONITOR_TIMING=true` is the deeper diagnostic mode for per-device SSH,
bundle parsing, and individual collection-section timings.

The PFC/ECN analyzer additionally reports its load, record parsing, history
pruning, HTML rendering, and atomic-write subphases. Analyzer JSON artifacts
are validated with a bounded parallel validator (two processes by default).
Producer-authored SHA256 sidecars allow large files to use an exact-byte hash
check; older or unmatched artifacts are fully parsed. Verbose output lists
deterministic per-file validation timings. Any malformed, missing, empty, or
stale artifact remains fail-closed and rolls the analyzer transaction back.

The separate transceiver firmware scan uses
`TRANSCEIVER_FW_MIN_INTERVAL=1800`, `TRANSCEIVER_FW_MAX_PARALLEL=10`,
`TRANSCEIVER_FW_SSH_TIMEOUT=300`, and
`TRANSCEIVER_FW_UNKNOWN_MODEL_POLICY=skip` by default. `TRANSCEIVER_FW_SKIP_MODELS="2410 SN4600"`
leaves out models besides those that are always skipped.

Bulk CLI defaults can also be tuned with `SEND_CMD_MAX_PARALLEL=25`,
`GET_CONFIGS_SSH_TIMEOUT=60`, and `TELEMETRY_MAX_PARALLEL=25`.

### Optical bias current health

Laser TX bias current is assessed using the module's own low/high warning and
alarm thresholds and alarm flags from the existing `ethtool -m` collection.
There is no universal 100 mA maximum and no additional switch command is needed.
The Optical page's expanded port details name the module (vendor, part and serial
number, for the order of another one), and show the module limits in mA and the
bias assessment; a bias alert identifies the affected lane, measured value and
available limit.

For CMIS modules (QSFP-DD, OSFP, QSFP112) a per-channel bias flag counts as
an alarm only together with a measured value beyond the corresponding limit:
`ethtool` can print a channel flag on the wrong channels, so a flag that is
On while the lane's bias is inside the module's limit is reported as
`module flag set, value in range` at Warning. Of SFF-8636 and SFF-8472 modules
(QSFP28, SFP28 and older) a low flag is none beside a value in range: their flags
are latched until somebody reads them, and the first scan after a port was shut and
opened again still has the flag of the time without laser. A high flag counts, as of
an ageing laser that draws too much between two scans. Without a measured value or a
valid limit a flag that is On counts for every module.

For example, an MMS4X00-NM-T reporting a 100 mA low alarm, 120 mA low warning,
480 mA high warning and 500 mA high alarm accepts a reading around 339 mA.
A reading at or above 480 mA raises a warning, while at or above 500 mA raises a
critical alarm. These are example module-reported values, not defaults for
other optics.

If sufficient valid module limits or flags are unavailable, the bias assessment
is explicitly unavailable rather than inferred from a fixed current limit.
RX power, TX power, temperature and voltage are graded as described under
[Optical module limits](#optical-module-limits) below. Breakout selection and
unused-lane exclusions also apply to bias checks.

A breakout sub-port (`swpNsM`) is graded only on the module channels it owns,
because `ethtool -m` returns the whole module for every sub-port. The
sub-ports of a cage share the module's channels equally and in order: on a
twin-port 2x400G module split in two, `s0` owns channels 1-4 and `s1` owns
channels 5-8. How many channels each sub-port gets is read from the DOM
itself: the channels of a link-up sub-port must be in service. For a module
with fewer optical lanes than host lanes (a 400G-DR4 split into 4x100G has one
optical channel per sub-port) this intentionally differs from the host-lane
view of `nv show interface <port> transceiver`. Known limit: only a link-up
sub-port whose wider block would include an out-of-service channel can rule
that block out. Until one does, for example while every sub-port is down, the
widest block the dump allows is used: the channels the module prints divided
by the number of sub-ports. A 400G-DR4 split into 4x100G prints eight
channels, so until then it is shown with two channels per sub-port (the third
and fourth sub-port on the unused channels 5-8); a link on the third or fourth
sub-port settles it.

### Optical module limits

RX power, TX power, module temperature and supply voltage are graded by the
limits the module prints for itself in the existing `ethtool -m` collection
(the `Laser rx power`, `Laser output power`, `Module temperature` and
`Module voltage` high/low alarm and warning `threshold` lines, printed alike
for CMIS, SFF-8636 and SFF-8472 modules). No additional switch command is
needed.

Each of the four parameters is decided separately. When the module's table
for a parameter is complete, consistent (four finite limits, in order, not
all zero, low below high) and physically plausible:

- a lane (or the module value) beyond an alarm limit is Critical and beyond a
  warning limit is Warning; a reading exactly on a limit is not beyond it
- a healthy reading close to a warning limit is Good: RX with a link margin
  below the configured margin + 3 dB or within 1 dB of the high warning, TX
  within 1 dB of a warning limit, temperature within 5 °C, voltage within
  0.05 V; otherwise it is Excellent
- the generic limits (RX -14 / +5 / +7 dBm, TX -11 / +4 dBm, temperature
  0-70 °C with a warning from 60 °C, voltage 3.0-3.6 V) are not applied to
  that parameter

A table is plausible when every limit it prints lies within -45 to 125 °C
(temperature), 2.5 to 4.0 V (voltage), or above -40 dBm and up to +10 dBm (RX
and TX power). Anything else is what an unprogrammed module prints (for
example -128 / +128 °C, 0 / 6.5535 V or 0.0001 / 6.5535 mW): the table is
ignored as a whole, the parameter keeps the generic limits, and the expanded
port detail says `module table ignored: implausible` together with the limits
the module printed. A limit printed as 0.0000 V is unset, like 0 mW for power.

A parameter whose table is missing, incomplete or inconsistent keeps the
generic limits. A limit that an incomplete table does print can still raise a
Warning or Critical, as for bias current. A Critical reading beyond a generic
RX power, temperature or voltage limit is named with its value and the limit,
for example `Module voltage out of range: 2.6000 V (limits: 3.0 to 3.6 V)`,
`SFP temperature too low: -5.0°C (threshold: 0.0°C)` or
`RX power too high: 8.00 dBm (threshold: 7.0 dBm)`. A generic TX power
finding names the value only (`TX power out of range: -12.50 dBm`), and a
generic Warning other than a low link margin is reported without value and
limit (`An optical power or temperature value is near its limit`).

Link margin is the RX power above the module's RX low alarm when the RX table
is valid (the row shows the lowest lane), otherwise above the generic -14 dBm
sensitivity. A lane whose margin is below
`thresholds.network.optical_power_margin` (dB, default 3) is Warning. Example:
with a module RX low alarm of -8.4 dBm and the default margin, a lane below
-5.4 dBm is Warning and a lane below -8.4 dBm is Critical.

A Warning or Critical grade ends when the readings that gave it are 0.5 dB,
3 °C, 0.03 V or 3 % of the bias current inside their limits. A module at a limit
would otherwise change its grade, and send a message, with every collection.
Until then the finding says that a value is near its limit. When you change the
margin, the next collection goes by the new one alone.

The Rx and Tx columns show the lane that explains the badge. The expanded
port detail lists for every parameter whether the module's limits or the
generic limits graded it, and a finding raised by a module limit names that
limit, for example
`RX power -9.00 dBm on lane 3 is below the module's low alarm -8.40 dBm`. The
module limits themselves are published in the per-device detail file
(`optical-details/<host>.json`) only, not in the export.

Every history sample records the level its margin counts from
(`link_margin_ref_dbm`) and the receive lanes it graded
(`rx_power_lane_ids`). When that level changes for a port, for example when a
module with other limits is plugged in, the port's earlier samples are
restated to it, so trend views such as the Ask-AI timeline see no step.

### Optical port states

The Optical page lists ports whose module has an optical path. Copper is
recognised from what `ethtool -m` prints for it: a `Copper pigtail` or `RJ45`
connector, `Passive Cable` or `Copper cable` technology, a
`Passive Cu cmplnce.` / `Active Cu cmplnce.` line, or a Base-CR / BASE-T
standard. DACs, active copper cables and copper SFPs are therefore not
listed. An active optical cable is optical: `No separable connector` alone
does not make a cable copper, and `AOC` / `Active Optical` in the transceiver
type, or a lane that carries light or laser bias, decides for optical. A
block without any diagnostic value on a port that never delivered optical
diagnostics is not listed either.

States beyond the health grades:

- **Down**: the port's link is down while its module still answers. The
  expanded row says what the receiver reads
  (`Link down, light present on all lanes`, `Link down, lane 2 at -16.0 dBm`,
  `Link down, no receive light on any lane`), names a lane that has neither
  light nor laser bias
  (`Link down, light present on lanes 1, 2, 4; lane 3 without light and without laser bias`;
  the unused upper half of a wider cage's channels is not named), and lists
  what can explain the outage: a laser bias alarm, a critical power,
  temperature or voltage reading, or a transmitter that reads no light
  although its laser is driven. When no channel of the module shows transmit
  light, that last one is a note
  (`TX reads no light while the laser draws 6.0 mA (failed transmitter or TX power not monitored)`),
  because the readings cannot tell a failed transmitter from a module without
  transmit power monitoring. Readings that only show a shut port (lasers off,
  no light) are not listed as alarms. A port whose link is up is never Down.
- **Unknown**: diagnostics are incomplete.
  `Module diagnostics could not be read although the link is up` means
  `ethtool -m` returned no data for a port that delivered diagnostics before.
  A port whose last measured reading was a fault also stays Unknown while that
  reading is missing: until it is measured again, another module is plugged
  in, or the link comes back without the lane that failed, and for 24 hours at
  most.
- **Unplugged**: a port that delivered diagnostics before now reads empty
  with its link down. That is told for a week, and not at all once the module,
  by its serial number, has come to another port of the fabric. The other end of an active
  optical cable prints the same number and was there before, so it does not count.
- **Not in use** (`unused` in the files): the port has a module and no link, and
  that is no fault. Somebody has shut it on the switch, or it has never had a link:
  not since the switch started, and not in any scan before. The column with the
  action says which of the two. It counts neither as an issue nor in the health
  figure. Once it has had a link, or gets enough light for one (the other end is there,
  and FEC or speed do not agree), a port without one is **Down**; where the other
  end is gone for good, shut the port in its configuration (shut by hand it is a finding of **Fabric Check**).

A power side the module does not monitor is not graded: when TX (or RX) power
reads no light (0 mW) on every channel of the module while the link is up,
the side is shown as N/A and the expanded row says
`Not monitored by this module`. Without a collected link state the same holds
for TX while the lasers are driven and the port receives light. On a port
whose link is down the readings are kept as they are. A temperature of
exactly 0.00 C and a voltage of exactly 0.0000 V are treated as not read, and
a malformed number as missing. A module that reports receive power as OMA
(`Receiver signal OMA`) is read like one that reports average power.

A row without any reading adds no history sample, so a module that stops
printing diagnostics keeps its Unknown row and is still reported as Unplugged
when it is removed.

In a breakout cage every sub-port reads the same module. Each sub-port row
keeps its own badge and the summary cards count rows, but a condition of the
module itself (module temperature or voltage, the module pulled or
unreadable) is reported as one finding that names the cage and its sub-ports
and carries the worst reading among them. `summary/optical-summary.json`, the
export `counts` and the report's `data-optical-*` attributes carry per-module
counts next to the per-port ones: `critical_findings`, `warning_findings` and
`unplugged_modules`. The Ask-AI correlation follows the same rule (see
[02f]).

## [10] authentication

web interface is protected with session-based authentication:

### default credentials:
```
admin / admin         # full access (includes Ansible Config Editor if configured)
operator / operator   # limited access
```

Change both after the installation, under **Setup → Users**. While an account still has the
password it was shipped with, **Setup** says so to administrators, with a link to that place.

### features:
- **session-based login**: login page with 8-hour session timeout
- **remember me option**: stay logged in for 7 days
- **links to a map**: the link to a view of a [topology map](#02q-topology-maps)
  opens that view after signing in
- **role-based access**: admin vs operator privileges
- **password management**: admin can change all passwords via UI, everybody else their own
- **user management**: admin can create/delete operator users
- **cable check**: five views for cabling work without a login (see
  [cable check](#cable-check))

### roles:

| Capability | Admin | Operator | Cable Check |
|---|:---:|:---:|:---:|
| View LLDP, Matrix, Link Flap, BER and Hardware | ✓ | ✓ | ✓ |
| Run the shared LLDP check | ✓ | ✓ | ✓ |
| View Fabric, the other analyses, Assets, Configs, Logs, Search, Tracepath, Telemetry, and Topology | ✓ | ✓ | — |
| Select Analysis Scope | ✓ | ✓ | — |
| Refresh Assets, and **Run Fabric Scan** in Search | ✓ | ✓ | — |
| Run per-report analysis/collection actions | ✓ | — | — |
| Open Ask-AI, Device Details, Commands, or Console | ✓ | — | — |
| Use Setup, SSH Setup, Provision, or Handover changes | ✓ | — | — |
| Edit topology | ✓ | — | — |
| Access Ansible-backed reports or tools, when configured | ✓ | — | — |
| Change the own password | ✓ | ✓ | — |
| Manage users | ✓ | — | — |

Authorization is enforced server-side; hiding controls in the UI is not the
security boundary.

### cable check:

Under **Sign In** the login page has a second button, **Cable Check**. It
opens one page, `/cable.html`, without a user name or password. The five tabs are
**Cable**, **Matrix**, **Flap**, **BER** and **Hardware**, each showing
that page of NFA as an operator sees it, and no menu. It is there for the
people who do the cabling: they see whether a cable is where the topology
expects it and whether its link is clean, and with **Run LLDP Check** they
check again after a change. On a phone the wide tables move sideways.

Anyone who can reach the login page of an NFA can use it. What that opens:

- the five views with their filters, the P2P names and **Download CSV**.
- **Run LLDP Check**, which makes NFA ask every switch for its LLDP
  neighbors. One check runs at a time and a later request replaces one that
  still waits;
- behind them, and nothing more: `/trigger-lldp`, the `device-locations` and
  the cabling `active-design` of `/inventory-api.sh`, and these files of the
  [login-protected paths](#login-protected-paths):
  `/monitor-results/link-flap-analysis.html`,
  `/monitor-results/ber-analysis.html`,
  `/monitor-results/hardware-analysis.html`,
  `/monitor-results/active-p2p.json`,
  `/monitor-results/transceiver_inventory.json`,
  `/monitor-results/ber-history/<device>.json`,
  `/monitor-results/.nfa-stale` and `/monitor-results/.nfa-current.json`.
  With the [exports closed](#close-the-exports), the six files named there as well.

The button opens a session of a kind of its own: it belongs to no account,
and the server refuses it everywhere else. Every other API, every other
report and file under the four login-protected directories, the admin
pages and the Console answer HTTP 403 to it, also when their address is
typed or asked for with `curl`. A page of NFA that is opened with it leads
back to `/cable.html`. **Run Analysis** on the three reports stays an admin
action. The session is the same for everybody who asks, lasts between 8
and 12 hours, and ends in the browser when the browser is closed; **Sign
in** on the Cable Check page leads to the login page.

Cable Check is on after an installation, and after the update that brings it. To switch it
off, clear **Offer Cable Check on the login page** under **Setup → Run
NFA → Cable Check** and save (or set `CABLE_CHECK=false` in
`/etc/nfa.conf`): the button is gone from the
login page, and the sessions that are open end with the next request. The
switch is kept by an update and travels in a backup.

### login-protected paths:

Every path under `/configs/`, `/hstr/`, `/downloads/` and `/monitor-results/`, directory
listings included, requires a valid session; the admin and the operator role
both qualify. Without one the answer is HTTP 401 with the login page as its
body, so `curl -f` fails. A script logs in once and keeps the cookie; a
session lasts 8 hours, or 7 days with `remember=true`:

```bash
curl -sS -c jar -d 'username=<user>&password=<password>' \
  'http://<host>/auth-api?action=login'
curl -fsS -b jar 'http://<host>/configs/<device>.txt'
```

The [machine-readable exports](#02j-machine-readable-exports-public-api) stay
public until they are [closed](#close-the-exports). The Guide (`/guide.html` and
the four files it reads under `/guide/`) always is: it is this README, the
Docker guide and the changelog, which say nothing about the installation. A link to one of the
four directories that is followed from another site (chat, wiki, web mail)
arrives without the session cookie (`SameSite=Strict`): the login page appears
and then leads to `/`. A bookmark or a typed address works. The session check
for these paths runs through fcgiwrap, as does the look at the switch of the
exports; while that service is down they answer 500. While every fcgiwrap
worker is busy the request waits, and it answers 500 when no worker has
answered the check within 60 seconds. The **Commands** page and the Verify
step of **Fabric Migration** run three device commands at a time, so four
people can use them at once before they occupy the twelve default workers;
with one to three workers (Docker: `NFA_FCGI_WORKERS`) one is enough.

On the server itself these directories below `/var/www/html`, and
`generated_config_folder` with the configurations for ZTP, are open to the account
NFA is installed with and to the group `www-data`, and closed to all others. A
backup script of another account needs that group: `sudo usermod -aG www-data <account>`.

A login that arrives over TLS gets the session cookie with the `Secure` flag,
and the client then sends it to `https://` addresses only; a login over plain
HTTP is unchanged. The Docker image has a TLS listener when `NFA_HTTPS_PORT`
is set (see [HTTPS](DOCKER.md#https)); a native installation has one only
where the operator added it to nginx, best as a site of its own that passes the
requests on to port 80: an update writes the site of NFA again.

The session cookie is named after the installation: `nfa_session_` and eight
characters that its first login chooses. A browser keeps cookies per host
name, not per port, so two NFAs on one host (a container published on
another port next to a native installation, say) keep separate sessions
this way. A script sends back the cookie it was given, with a cookie jar as
above, instead of building the name.

Every answer carries `X-Frame-Options: SAMEORIGIN` and `X-Content-Type-Options:
nosniff`, and none names the version of nginx. A page of another address, such as
a portal, cannot show NFA in a frame; let it open NFA in a tab.

### login attempt limit:

Only what a password can be guessed with is limited (`/auth-api` with
`action=login` or `action=change-own-password`); session
checks, pages and the health check are not.

| Scope | Allowed | Then |
|---|---|---|
| per client address (IPv4 or IPv6) | 6 attempts in a row | 1 every 10 seconds |
| all addresses together | 21 attempts in a row | 1 every 2 seconds |

Successful logins count as well. An attempt over the limit gets HTTP 429 with
`Retry-After: 10` and the body
`{"success": false, "error": "Too many login attempts. Wait a few seconds and try again."}`,
and nginx writes a `limiting requests ... by zone "nfa_login_client"` (or
`"nfa_login_all"`) line to its error log. No account is locked and nothing
is stored: the limit lifts by itself once the attempts stop. The values are
fixed in the nginx site file (`etc/nginx/sites-available/nfa`); there is no
setting for them. Behind a reverse proxy or NAT all users arrive from one
address and share its limit. An integration should reuse its session cookie
instead of logging in for every call.

Both features need nginx's `auth_request` and `limit_req` modules. The Docker
image and the Ubuntu `nginx` package have them; a reduced build such as
`nginx-light` may not, and `nginx -t` then rejects the site file.

### user management (admin only):
1. login as admin
2. open **Setup → Users** (`setup.html?step=users`), or click username in sidebar and select "User Management"

**capabilities:**
- view all existing users and their roles
- create new users (automatically assigned "operator" role)
- delete users (except admin)
- deleted users are immediately logged out

**security rules:**
- new users can only be created with "operator" role
- admin user cannot be deleted
- users cannot delete themselves

### change passwords:
1. login as admin
2. open **Setup → Users**, or click username in sidebar and select "Change Passwords"
3. choose user and set new password

An operator finds **Change my password** in the menu under the username. It asks for the
current password, and wrong ones count as attempts to sign in.

Changing a password ends every other session of that user at once; only the
session that made the change stays logged in. A session that was opened with
a default password therefore does not outlive the change.

**important**: change default passwords after installation!

## [11] alerts & notifications

get state-change alerts and scheduled health summaries via Slack.

### web UI (recommended)

The **Setup → Notifications** step (see [03b]) configures everything from the
browser: master and Slack enable/disable, webhook URL + channel, alert mode,
minimum repeat interval and per-type toggles for individual alerts, key
thresholds, and a **Send test alert** button. Changes are validated and
written atomically while preserving existing comments and unrelated YAML
keys. In the default summary mode the summary covers every type, whatever the toggles say; what
only `immediate` mode tells is named under [alert types](#alert-types). The critical alerts in
`alert_strategy.always_immediate` (a lost BGP neighbor, a BGP session that flaps, CPU or ASIC
temperature, a failed fan, a reboot, a restarted service) still go out at once, one by one: for
these the Hardware, Network and System toggles and the minimum repeat interval count.
Keep the interval below three hours: critical log lines are in the report for that long, and with
a longer one a line can come and go while a message has to wait.
Summary times are configured directly in `notifications.yaml`.

### manual (CLI)

```
cd ~/nfa
nano notifications.yaml                               # add webhook URLs + enable alerts
python3 verify_alerts.py                             # test configuration
```

### setup webhooks:

**slack:**  
1. go to https://api.slack.com/apps → create app → incoming webhooks
2. activate → add to workspace → choose channel → copy webhook url

**behind a company proxy:** put `https_proxy=http://proxy.example.com:3128` into
`/etc/environment` on the NFA server. The alerts and the test button of Setup use
it from the next run on. The AI has a proxy field of its own. A proxy that looks
into TLS signs with a CA of the company: `CERTIFICATE_VERIFY_FAILED` goes away once
that CA is in `/usr/local/share/ca-certificates/` (`.crt`) and
`sudo update-ca-certificates` has run. In a container, see
[DOCKER.md](DOCKER.md#behind-a-company-proxy).

### alert types:
- **hardware**: cpu/asic temp, fan failures, memory usage, psu issues, and any temperature sensor that the switch itself calls `high` or `critical`, and a leak of the coolant
- **network**: bgp neighbors, MLAG pairs, critical EVPN Multihoming segments, VNIs that reach no other switch, possible loops, a MAC address at a server port of two switches, excessive link flaps, optical health, and BER
- **routes**: a VRF that lost its BGP routes or disappeared, and a route table that shrank
- **fabric check**: the two ends of a link with different MTU, speed or FEC, a port without a VLAN of its configuration, a switch in maintenance mode (a warning), a switch that does otherwise than its own configuration says ([what is compared](#a-switch-that-is-not-as-configured)), and configurations that disagree in two collections in a row: a gateway, its MAC, a subnet, VRF or L3VNI that is another one on some switches, a router ID, VTEP address or link net that is used twice. What is of switches and not of links can stand for weeks, and has a message of its own: beside it the end of a link's fault is told as well
- **system**: normalized 5-minute CPU load per core, disk usage, a clock that is not synchronized, and a service (`frr`, `switchd`, `nvued`, `lldpd`, `clagd`, `neighmgrd`, `rsyslog`, a DHCP relay) that is not running, or hangs (`nvued`, `lldpd`), and what the switch itself calls "Not OK" (`nv show system health`) when nothing else here does
- **topology**: LLDP validation mismatches
- **logs**: critical, error, and warning system log findings
- **duplicate**: authoritative active/quiesced IP-DAD counts and collection coverage
- **fabric availability**: total-fabric outage and recovery from current Assets reachability
- **recovery**: automatic notifications when issues resolve
- **ports and packets**: a port that its switch itself has shut (BPDU guard, link flap protection) and that is in no design, where a cable of the design is a failed one of LLDP; ports that discard packets of the lossless class, as none or some (not where the configuration of the switch has none, no RoCE or one of its lossy modes, no PFC, and no pause frames of that class pass its ports); and a BGP update storm (a session gets 30 messages a minute more than at its quietest, critical from 120, and three times its usual number), with its switches, the route that comes and goes and who sends it (`172.31.79.0/31 from leaf-06 comes and goes`; while a storm lasts the scan reads the BGP table of one of its switches four times within ten seconds, never one of more than 50,000 paths; where many routes change and each of them once, as on a morning when everybody starts to work, it is no storm, as long as there are as many as the messages need). Each once two scans in a row have seen it
- **only in `immediate` mode**: a configuration that changed, and each switch of a BGP update storm in a message of its own

### how it works:
- **smart detection**: individual alerts are stateful and deduplicated; the default summary mode also sends scheduled health summaries at its configured times (09:00 and 17:00 by default)
- **summary changes**: between its scheduled times the summary is re-sent only when one of the counts it tracks changes: warning, critical, down, unplugged, unknown and coverage counts, and the device, BGP, asset, LLDP and duplicate counts; when a critical log line, or a port with critical flaps, critical errors or a critical optic, comes that it did not name yet; of the log lines first what is there once, the oldest of it before what followed (that one of several is over is no message). Servers reboot all day, so that the link of a port, or the session with a host on an interface or with a dynamic neighbor, went down is one line for all switches with their number (`12 links, as 14:05 leaf-08: ...`). When three servers or more behind a switch leave within half an hour, with eight links or sessions at least, the switch has a line of its own (`14:02 leaf-08: 20+ links, as ...`): a rack went dark. A configured neighbor with an address, a provider, a firewall or a host, is told by its name, and so is one that somebody removes; one of a `listen range` counts with the hosts. A line is in the report for three hours, so each has the time when it was written, by the clock of the server. What the last summary named and the log does not say any more is in the next one, as "no new line for three hours, which does not say that it is over"; that alone is no message while something else is critical. The summary is also re-sent when an MLAG pair breaks, gets a warning or is healthy again; and when a VRF loses its BGP routes or disappears, an EVPN Multihoming segment gets critical, a VNI of a switch reaches no other switch any more, a BGP session brings no prefixes any more, the MACs of a VLAN begin to move between two switches (a possible loop), a port lacks a VLAN of its configuration or the two ends of a link differ in MTU, speed or FEC, a switch does otherwise than its configuration says or is in maintenance mode, configurations disagree, a MAC address is at a server port of two switches, a switch shuts a port, packets of the lossless class are discarded or a BGP update storm begins, and when that is over. Devices or ports moving between Excellent and Good, and BER ports moving between graded, idle and awaiting a sample, do not trigger a new summary. Of the warnings of Hardware, optics, BER, BGP, logs and flapping ports only none or some counts, because on a large fabric a few are always there: while one is open, a second one shows on its page and in the scheduled summaries. A critical one goes out with the next scan, at most one summary in the minimum repeat interval unless the whole got worse. A service that does not run and a clock that nobody sets are named (`frr is not running on leaf-04`), and each of them counts.
- **open issues in the summary**: up to 25 lines, the critical ones first. Of these, what the last summary did not say stands above the rest. A line names three of its ports or switches, the new ones first.
- **BER and optics in the summary**: BER ports that are idle (no traffic and no errors: unused or down) or still collecting a traffic sample are shown as `Idle` and `Awaiting Sample` in the BER block; neither raises an issue or turns the summary into a warning. Unplugged optics are counted per port (`N ports with an expected module unplugged`), so one module pulled from a 4x breakout cage reads as 4 ports.
- **a few symbol errors**: a port with new PHY symbol errors has a warning on the Link Error page for that scan. When that is all, it sends no message in any mode and is no issue in the summary, which counts it in the BER block (`Warnings: 3 (2 for symbol errors alone)`). From 1,000 in ten minutes on they are critical and are told.
- **immediate mode, optical**: a link-down, unplugged or unreadable port does not hide a degrading one on the same switch. A warning that appears next to such a port is sent at once as `Optical Warning` (`a warning condition; a monitored optical link is also down`, `...; an expected optical module is also unplugged` or `...; current diagnostics are also incomplete or unknown`). When it clears, `Optical Warning Cleared` (after a critical: `Optical Critical Cleared`) reports that the other condition is still there. This recovery is sent only when every port that was degraded is healthy again and no other port failed; if the degraded port itself went down, stopped answering or was pulled, the normal warning for that condition is sent instead. The message names the degrading ports (`a critical condition: swp7 critical, swp6 warning`) and, without a critical one, those that are down, unplugged or unreadable (`a monitored optical link is down (swp9)`), and one more degrading port sends another message. That some port goes down, unreadable or unplugged next to a lasting warning is told once when it comes and goes. A critical condition still outranks everything.
- **immediate mode, BER**: idle ports do not grade a switch, so an unused port does not keep it in `BER Warning`. While idle ports are left ungraded, the recovery reads `no warning or critical condition; N idle ports are not graded` instead of `healthy`.
- **default 10-minute evaluation**: scheduled alerts run as part of the complete `nfa` pipeline; a total-fabric outage/recovery pre-check runs after Assets collection, followed by the normal alert evaluation after monitoring reports are published
- **customizable**: adjust thresholds in notifications.yaml. A section left empty uses the defaults. `link_flaps_per_hour: 0` or `link_flaps_critical: 0` switches that grade off, in the alerts and on the Link Flap page. `thresholds.network.optical_power_margin` is in dB. A value that is negative or not a number is ignored: the optical analysis keeps the 3 dB default and says so once per run in its output
- **state tracking**: prevents duplicate alerts, tracks recovery
- **many switches at once**: the same alert on more than five switches in one scan is one message, and so is its end: `🔥 BGP down on 128 switches`, `All of them lost spine-03. leaf-001, leaf-002, leaf-003 ... and 125 more`. Up to five switches get a message each. A message about BGP neighbors names them: `leaf-007 lost spine-03 (swp33s0), down for 12 minutes`.
- **one more BGP neighbor**: a neighbor that is lost while its switch already has the alert sends another message, with all that are lost now, the newest first, at most one per minimum repeat interval. One that was back for an hour is told again.
- **what comes and goes**: a BGP neighbor, a connection of the LLDP topology, a link of Fabric Check, a VNI, a segment, an MLAG pair, the routes of a VRF, a duplicate address, a part of the hardware, a value at its limit (temperature, memory, load), a service, a port or a session that flaps, a session that floods, a port with bit errors, an optical module, a critical log line, or a switch that is wrong again within an hour is the same fault. It sends no second message, and from then on, until six hours after it came back last, its end is told when it has stayed away for an hour (at once with a minimum repeat interval of 0). When its end was told before it came back, or a message left it out, its return is told once more; one that goes on like that is told again when it has stayed for an hour. A critical log line is an event: the immediate mode tells one that is written again after the one before has left the report, three hours later. The summary does the same, and has a line for what comes and goes and is not there at that moment (`more critical BER`: of what has no name, there are fewer in this scan). What nobody was told of is told at once, whatever else is open or comes and goes. Only while a switch has a dark link, or a warning in its log, a second one of that kind has no message of its own in the immediate mode, a dark link until it has been dark for an hour, as one beside a critical module: the pages show both. Of several VNIs, segments, pairs, links or VRFs that were told, those that are well again are no message of the immediate mode; the last one is. When only warnings are left they take the place of what was critical.
- **when Slack does not take the messages**: Slack takes about one message per second. NFA waits when Slack asks for a pause, but a scan loses at most about a minute on Slack, also when Slack cannot be reached. Messages that are left go out with the next scans. In the default summary mode the summary goes out first.
- **links**: a message about a device has two buttons, **View Details** (its device page, for admins) and **Show on Map**; every other message has **View Dashboard**. They lead to `server_url` in `notifications.yaml`, in Setup the **Server URL**. Without one, or with an address such as `localhost` that leads each reader to their own computer, the messages have no buttons
- **a value at its limit**: a warning or critical temperature, memory usage, disk or PSU efficiency ends 3 °C or 3 % inside its limit, a CPU load a tenth of the limit inside it, on the Hardware page and in the alerts. Such a value passes its limit both ways all day; each time would be a message. Until it ends, the dot beside the value says `still near its limit`. When you change a limit, the next scan goes by the new one alone.
- **when an alert closes**: a missing measurement is not a recovery, so an alert stays open while the port, link, sensor or device that raised it cannot be read. Only its own evidence counts; the rest of the switch or fabric does not have to answer. The wait ends early when there is nothing left to read, and after 24 hours at the latest:
  - *BER*: `l1-show` is skipped or not available on that switch.
  - *optics*: another module is in the port, or the link came back without the lane that failed.
  - *Fabric Check*: a device of the link left `devices.yaml`, one of its ports is gone or down, or both ports are cabled elsewhere. Such a link closes its alert without a message.
  - *CPU sensors, PSUs and fans*: absent from three complete samples in a row. The recovery message then ends in `no longer reported: PSU3`.
  - *BGP session flaps*: the session was shut down or stayed down. The recovery message lists it after `Not established now:`.
  - *BGP neighbors*: the neighbor is no longer configured, seen in two collections in a row. Its alert closes without a message.
  - *Routes*: `Route Tables Stable` goes out when the lost BGP routes, or the VRF, are back; for a table of 50 routes or more that is four fifths of them. A table that only shrank ends the same way, or after a day. A VRF that does not come back is given up after a day, and one without BGP routes after a week: `Route Table Anomalies Cleared` names them.

  A switch that is not collected at all keeps the alerts about itself until it answers again or leaves `devices.yaml`; its outage has an alert of its own.
- **recovery on a partial collection**: when other devices were not collected, `Route Table Anomalies Cleared` and `Fabric Link Mismatches Cleared` replace the usual recovery titles and the message says `Only N of M devices were collected.`
- **administratively shut BGP neighbors**: they keep a switch at warning on the BGP page, but do not keep a `BGP Neighbors Down` alert open. The recovery reads `All BGP neighbors established, except N administratively shut down`. In immediate mode, `BGP Neighbor Warning` takes its place until they are no longer shut.
- **removed devices**: when a device leaves `devices.yaml`, its open alerts are forgotten without a message. If it is added back with the same fault, the fault is announced again.

Alerts start after both the master notifications switch and Slack are enabled
and a valid webhook is configured. Check `~/nfa/alert-states/` for the last state of each
alert; messages are not kept.

On upgrade from 0.1.62 or earlier, an open device or fabric outage may
have a timestamp without a delivery receipt. Older versions also recorded
timestamps while Slack was muted. With recovery messages enabled, the first
healthy check schedules a single informational status message explaining
that earlier delivery is unconfirmed. If the outage is still present, NFA
announces the active outage and tracks its delivery for a normal recovery.
Open CPU, ASIC, fan and BGP session flap alerts of those versions are closed
the same way, with one informational message each.

Upgrades of LLDPq 4.3.1 or earlier could send one extra summary or one
`BER Recovered` or `Optical Warning` per switch when the analyzers first processed
old history. See the [LLDPq 4.3.1 upgrade notes](CHANGELOG.md#lldpq-431-upgrade-notes).

## [12] streaming telemetry

real-time telemetry dashboard with OTEL Collector + Prometheus (optional feature):

### installation options

**option 1: during install**
```bash
./install.sh
# Answer "y" to "Enable streaming telemetry support?"
```

**option 2: enable later (native install)**
```bash
./install.sh --enable-telemetry    # installs Docker, starts stack automatically
```

Both options install Docker when it is missing, from `get.docker.com`. Where that
cannot be reached, a new installation says so and goes on without telemetry: install
Docker from a source of your own, then run `./install.sh --enable-telemetry`.

A new Docker takes `172.17.0.0/16` for itself and the networks behind it for the stack. Where a
switch of `devices.yaml`, or the computer from which you are logged in, has an address in
`172.17` to `172.19` and the server knows no route of its own to it, Docker is not installed:
it would not be reached any more. Give Docker networks that your site does not use, in
`/etc/docker/daemon.json`, and run the command again:

```json
{"bip": "192.168.250.1/24", "default-address-pools": [{"base": "192.168.251.0/24", "size": 26}]}
```

It is not installed either on a server with `containerd` and without Docker, such as a node of
Kubernetes: its packages would replace that one. And the stack does not start where one of its
ports (4317, 4318, 8889, 9090, 9093) is taken, by a Prometheus of your own for instance.

On a host without an overlay file system, and only when it has just installed Docker and
`/etc/docker/daemon.json` does not exist, the installer writes
`{"storage-driver": "vfs"}` to that file and restarts Docker. Where Docker was already
installed, the file and the Docker service are left alone. `vfs`
stores every layer as a full copy: the three images of the stack take 4.6 GB with it and
0.8 GB without. NFA 0.1.89 and earlier wrote the file on every host on which they had installed
Docker. To set it yourself, add `"storage-driver": "vfs"` to `/etc/docker/daemon.json` and run
`sudo systemctl restart docker`: the images and containers that exist then
are no longer shown. LLDPq versions up
to 4.2.x wrote the file also for a Docker installation that was already there
and had none. On such a host the file stays; to return to the default driver,
run `sudo docker compose down --rmi all` in `~/nfa/telemetry`, delete it, restart Docker and start the stack again (its
images are then pulled again, the metrics stay). Without the first step the old copies stay under `/var/lib/docker/vfs`.
`--disable-telemetry` does not touch the file.

**disable — native install:**

```bash
./install.sh --disable-telemetry   # stops containers, removes volumes, updates config
```

**option 3: Docker deployment**

Docker deployments use a separate host-side telemetry stack and do not
require NFA container recreation. Follow the [Docker streaming telemetry
guide](DOCKER.md#streaming-telemetry) for bridge/host-network addressing,
persistent configuration, enable/disable, and metrics-retention behavior.

### workflow

| Action | Tool | What Happens |
|--------|------|--------------|
| Install stack (native) | CLI: `./install.sh --enable-telemetry` | Docker installed, stack started |
| Install stack (NFA in Docker) | Host workflow in `DOCKER.md` | Hardened separate telemetry stack started without recreating NFA |
| Enable on switches | Web UI: Enable Telemetry | Selected switches configured, metrics flow |
| Disable on switches | Web UI: Disable Telemetry | Selected switches unconfigured |
| Remove native stack | CLI: `./install.sh --disable-telemetry` | Containers, volumes, and metrics history deleted |
| Stop Docker-host stack | Host `docker compose stop` | Containers stop; metrics volumes remain |

### enable on switches

from the web UI (admin only):
1. go to **Telemetry** page (`http://<server>/telemetry.html`)
2. click **Configuration** tab → **Enable Telemetry**
3. enter your Collector IP (the server running OTEL)
4. select devices to configure (grouped by inventory, with real-time status)
5. click **Enable on Selected Devices**

**note**: operators can view the dashboard but cannot enable/disable telemetry.

Before it prepares anything on a switch, NFA runs `nv config diff` there
with the device SSH account (`username` in `devices.yaml`, `cumulus` by
default). A switch that has pending, un-applied NVUE changes is left
untouched and counted as failed, while the other switches continue:

```text
Failed: Pending un-applied NVUE changes on this switch, nothing was changed. Review them with 'nv config diff', then apply or 'nv config detach' them and retry.
```

The device account is shared, and `nv config apply` would apply the whole
pending revision, not only the telemetry settings. Look at the change with
`nv config diff` on the switch, apply it or run `nv config detach`, and retry.
**Disable Telemetry** is guarded the same way; there is no setting that turns
the check off.

Both apply and do not save. A switch without `auto-save` loses the setting with its
next start, and **Fabric Check** names it: run `nv config save` on it.

A switch whose `/etc/network/interfaces` or `frr.conf` was not written by NVUE, and has more in it
than a new switch, is left alone as well: `This switch is configured by files: ...`. NVUE would
write over them. The same holds for a file of NVUE that somebody has changed since. Set telemetry
there with the tool that writes those files. What NVUE is told to leave alone does not count
(`nv set system config apply ignore`, `overwrite controlled`).

Such a file is `authorized_keys` of the account too, where NVUE has keys for it and somebody has
added one to the file, as `ssh-copy-id` does with that of NFA: NVUE would write its own again, and
NFA could not log in any more, whoever starts that apply. Give the key to NVUE: `nv set system aaa user
cumulus ssh authorized-key nfa key KEY`, the same with `type ssh-ed25519` (or `ssh-rsa`), and `nv config apply`.

`ai-ethernet-stats` came with Cumulus Linux 5.14. On an older switch NFA leaves
these two commands out and says so; the chart of adaptive routing is empty for
it.

When one of NFA's own `nv set`/`nv unset` commands or its
`nv config apply -y` fails, NFA runs `nv config detach` in the same session
and shows NVUE's error, so its half-prepared change does not block the next
attempt. When that error contains `Stale revision`, the line ends in
`- NFA detached its own staged change, retry`. Limits of the check:

- it sees only the pending revision of the SSH account NFA uses
- a change prepared with that account in the seconds between the check and
  the apply is still applied together with the telemetry settings
- if the 120-second timeout strikes during the apply, nothing is detached;
  the next attempt then reports pending changes, and `nv config detach` has
  to be run on the switch
- the command preview in the dialog shows neither the check nor the detach, nor that a
  switch leaves the collector address that NFA gave it before

### dashboard features
- **real-time metrics**: interface throughput, errors, drops
- **chart visualization**: time-series graphs with device filtering, the 20 highest switches of a large
  fabric; a switch that has stopped sending leaves a gap. A point is the mean of two minutes, and in
  the last 24 hours the highest of such means in six
- **drops**: inbound and outbound discards and the drop events of a port together, as the alert
  `HighPacketDrops` counts them
- **top interfaces**: top 20 interface utilization ranking across fabric
- **AI ethernet stats**: TX wait, buffer utilization, pause frames, adaptive routing activity, ECN marked packets
- **auto-refresh**: updates every 30 seconds
- **a switch that has gone silent** stays in the list for a day, as `sends nothing now`

### available metrics
| Metric | Description |
|--------|-------------|
| Interface Stats | TX/RX bytes, packets, errors, drops |
| AI Ethernet Stats | TX wait, buffer utilization, pause frames, adaptive routing activity, ECN marked packets |

NVIDIA lists the byte, error and discard counters of a port from Cumulus Linux 5.13
on. 5.15 and 5.16 send the received bytes under another name
(`ether_stats_octets`, NVIDIA 4909312); NFA reads both.

### configuration files

Native installs use `~/nfa/telemetry/`. The [Docker telemetry
procedure](DOCKER.md#streaming-telemetry) copies the same tree to
`$HOME/nfa-telemetry/` on the Docker host:

```
telemetry-directory/
├── docker-compose.yaml           # container orchestration
├── config/
│   ├── otel-config.yaml           # OTEL Collector config
│   ├── prometheus.yaml           # Prometheus scrape config
│   ├── alertmanager.yaml         # notification config (edit for Slack/email)
│   └── alert_rules.yaml          # alert definitions
├── start.sh                      # management script
└── README.md                     # detailed setup guide
```

The three images have fixed versions, the ones the release was tried with; an
update of NFA brings newer ones and starts the stack again with them, unless you have changed
`docker-compose.yaml`: then take them over from `docker-compose.yaml.new`. A server
without internet needs them first (`docker pull` and `docker save` on another
machine, then `docker load`); until then the running stack goes on as it is.

An update of NFA keeps the files in `config/`. A page that shows
`Collector: not running`, and a collector that restarts again and again with
`resource_to_telemetry_conversion is disabled`: OpenTelemetry Collectors from
0.166.0 on do not start with the `otel-config.yaml` of NFA up to 0.1.81. An
update replaces that file unless you changed it. With your own changes, take
the processor `transform` from the new file and remove the option. The
`alert_rules.yaml` of NFA up to 0.1.86 is replaced in the same way.

### nfa.conf options

```bash
TELEMETRY_ENABLED=true              # feature enabled
PROMETHEUS_URL=http://localhost:9090 # Prometheus API endpoint
TELEMETRY_COLLECTOR_IP=192.168.1.100 # saved collector IP (auto-set); behind it, each with a comma, those it had before: NEW,OLD:4317
TELEMETRY_COLLECTOR_PORT=4317        # saved collector port
TELEMETRY_COLLECTOR_VRF=mgmt         # saved VRF
```

### ports reference
| Service | Port | Description |
|---------|------|-------------|
| OTEL Collector | 4317 | OTLP gRPC (switches connect here) |
| OTEL Collector | 4318 | OTLP HTTP |
| OTEL Collector | 8889 | Metrics for Prometheus |
| Prometheus | 9090 | Web UI & API |
| Alertmanager | 9093 | Alert notifications |

None of them asks for a login, and Docker opens a port past `ufw`. 4317, which the switches need, is open on
every address of the server; the others answer on the server itself alone, at `127.0.0.1`, where NFA reads
them. To see the screens of Prometheus on your own machine, open a tunnel, `ssh -L 9090:127.0.0.1:9090 <server>`,
and then `http://localhost:9090`. To open a port for others, add a line for them below it in
`~/nfa/telemetry/docker-compose.yaml`, such as `- "192.0.2.10:9090:9090"`, and run `sudo docker compose up -d` there. The line
with `127.0.0.1` has to stay: without it the Telemetry page, the maps and Ask-AI get no metrics, unless `PROMETHEUS_URL` names
the other address. Who can reach 9090 can read every metric and, by the admin API of Prometheus, delete them. An update keeps that file when
you have changed it, and puts the one of the new version beside it as `docker-compose.yaml.new`: look at the
versions of the images there.

### how long the metrics are kept

Prometheus keeps them for 30 days, or up to 30 GB where that is reached first: the oldest go then. Calculated, not
measured: 0.3 to 0.7 GB for each switch and 30 days, so the limit counts from some 50 to 100 switches on. To keep
more, raise `--storage.tsdb.retention.size` in `~/nfa/telemetry/docker-compose.yaml` and run `sudo docker compose up -d`
there. NFA up to 0.1.89 had no such limit: write the line into that file before the update to 0.1.90, which keeps a changed
file, or what is above 30 GB is deleted with it.

### pre-configured alerts
- **HighInterfaceErrors**: more than 10 errors/sec for 5 minutes
- **HighPacketDrops**: more than 100 drops/sec for 5 minutes
- **FrequentLinkFlaps**: more than 5 carrier changes in 5 minutes
- **RxBufferSaturation**: RX buffer full for 5 minutes
- **HighCrcOrFcsErrors**: more than one CRC or FCS error/sec for 5 minutes
- **EgressHoqDiscards**: head-of-queue discards for 5 minutes
- **DeviceUnreachable**: the OTEL Collector does not answer for 2 minutes
- **NoSwitchTelemetry**: no metric from any switch for 5 minutes; one switch that stops
  raises no alert

Prometheus shows them under **Alerts**. Nothing is sent anywhere until you
enter a receiver in `config/alertmanager.yaml`. BGP, fans, temperatures and
links that are down are watched by the collection of NFA, not by telemetry.

### a switch with a collector of its own

VRF, encryption and interval are settings for all destinations of a switch. **Enable** leaves a switch
alone that sends its telemetry somewhere else and not to NFA, and names that address. To send it to NFA
too, add it there: `nv set system telemetry export otlp grpc destination ADDRESS`, and apply. The collector of NFA takes no
encryption: a switch that encrypts cannot send to both. Choose such a switch neither in **Enable** nor in **Disable** after
that: the first sets the three for both again, the second ends both.

### safe disable behavior

when disabling via web UI:
- `ai-ethernet-stats`, `interface-stats` and the whole `export` below
  `system telemetry` are removed from the selected switches, together with an
  export to another collector that you may have configured there
- other telemetry settings, such as histograms, are preserved
- docker stack continues running; **Remove Stack** beside it, or the CLI, deletes it with all
  metrics. Disable the switches first: without a stack the page is closed, and they go on sending
- metrics history is preserved

when disabling via CLI (`--disable-telemetry`):
- containers and volumes are completely removed
- all metrics history is deleted
- feature is marked as disabled

## [13] troubleshooting

```bash
# check if cron is running, and whether it starts the jobs
systemctl is-active cron
cat /etc/cron.d/nfa
sudo journalctl -u cron --since -1h | grep -E 'bin/nfa\)|expired' | tail -5

# check if trigger daemon is running
pgrep -af nfa-trigger

# run the complete pipeline with diagnostics
/usr/local/bin/nfa -

# check current/stale generation metadata and failure reasons
ls -la ~/nfa/monitor-results/.nfa-current.json \
       ~/nfa/monitor-results/.nfa-stale \
       ~/nfa/monitor-results/.pipeline-inputs/collection_status.json
tail -50 ~/nfa/monitor-failures.log

# check published reports
ls -la /var/www/html/monitor-results/

# check trigger logs (refreshes requested on the pages)
tail -50 ~/nfa/trigger-refresh.log

# check the most recent autonomous AI attempt/result
tail -50 /var/lib/nfa/ai/nfa-ai-analyze.log

# check telemetry stack
~/nfa/telemetry/start.sh status

# test prometheus connection
curl 'http://localhost:9090/api/v1/query?query=up'
```

`expired password for user <account>` in the journal of cron: it starts no job
of an account whose password has expired, so the reports stop on the day a
password policy ends it. Give the account a new password, or none that ages
(`sudo chage -M -1 <account>`); the jobs go on within a minute.

**The NFA server got another address.** The web UI, the collections and the
schedule go on by themselves. The old address stays where it was given to others:

| Where | What to change |
|---|---|
| **Provision → DHCP Server** | the ZTP Provision URL of each pool |
| **Provision → ZTP → Quick Settings** | the image server |
| **Telemetry** | enable it again with the new collector address, all at once or some at a time: a switch sends to the old one until then. An address that was given up before NFA 0.1.87 is not known: write it behind the new one first (`NEW,OLD:4317`) |
| **Setup → Notifications** | the Server URL, which the buttons of a message lead to |

Exit status `75` means another compatible collector currently owns the shared
pipeline lock (or a queued scheduled run was superseded by a newer completed
generation); it is not an analyzer failure. A stale marker reason beginning
with `disk_full:` means publication staging was refused before collection due
to insufficient web-filesystem space. In Docker, run the same checks with
`sudo docker exec -u nfa nfa ...`; persistent-volume and fresh-start
permission guidance is in [DOCKER.md](DOCKER.md). On a Cumulus switch the
services run inside the management VRF. `nfa`, `get-conf`, `send-cmd`,
`pping`, `curl` and an interactive `bash` join it by themselves; prefix every
other command that needs the network or a service on `localhost` with
`nfa-vrf` (see [Management VRF](DOCKER.md#management-vrf)).

## [14] Provision (ZTP & Device Management)

Provision is an admin-only workspace for Zero Touch Provisioning and device
lifecycle management. It contains these tabs:

| Tab | Purpose |
|---|---|
| **Discover** | Scan a subnet for devices and run post-provision actions. |
| **Inventory** | Manage hostname, MAC, IP, serial, role, status, DHCP selection, and static bindings; import/export CSV and rebuild `devices.yaml`. |
| **Handover** | Classify switches as Commissioning or Handed Over without changing inventory or collection. |
| **DHCP Server** | Configure and inspect the DHCP service, its pools, static reservations, and logs. |
| **ZTP** | Manage the provisioning SSH key, quick settings, OS images, serial mappings, generated NVUE configs, and ZTP script. |
| **Upgrade** | Upgrade already-running switches with candidate discovery, prechecks, batching, verification, and queue controls. |
| **Base Config** | Deploy the standard base configuration files to selected devices. |
| **Guide** | Display the new-device provisioning workflow. |

### Discover Tab

The subnet scanner uses ping and SSH probes to classify devices:

| Device Type | How Detected |
|-------------|-------------|
| **Provisioned** | SSH key authentication works |
| **No Key** | SSH connects but the key is rejected |
| **Other** | The SSH probe is refused, times out, or otherwise does not complete successfully |
| **Unreachable** | No reachability evidence is found through ICMP, TCP/22, ARP, or SSH |

Additional indicators identify MAC mismatches and reachable addresses with no
inventory binding. Results load from a persistent cache; **Scan** starts an
immediate full scan. Automatic scanning is configurable as Off, 3, 5, 10, or
15 minutes, with 5 minutes (`SCAN_INTERVAL=300`) as the default.

The discovery range accepts comma-separated IPv4/IPv6 addresses, bounded ranges
and small CIDRs, for example
`192.0.2.10-192.0.2.20,2001:db8:100::10-2001:db8:100::20,2001:db8:200::/126`.
Expansion is limited to 1500 targets before scanning; an IPv6 `/64` is rejected.
IPv6 probes use ICMPv6, TCP/22, SSH and NDP where available. A stale NDP entry
alone does not mark a device reachable. Importing an IPv6 discovery result into
Inventory keeps DHCP disabled and does not run post-provision actions.
See [IPv6 support](#03c-ipv6-support) for complete examples and unsupported features.

When Discovery Range is empty, NFA reads the first IPv4 subnet declaration
in `dhcpd.conf` that is not commented out. For a `/24`, the default range is
`a.b.c.10-a.b.c.249`. Other subnets use the configured netmask. For example,
`192.0.2.192/27` selects `192.0.2.193-192.0.2.222`. If the subnet is missing,
invalid or exceeds 1500 targets, the scheduler starts no new scan. **Scan** shows
`No discovery range configured. Enter a range of up to 1500 targets in Discover.`

The Discover tab also owns the discovery IP range and the independent
post-provision toggles for Base Config, ZTP disable, and hostname assignment.
Their persisted defaults are `AUTO_BASE_CONFIG=true`,
`AUTO_ZTP_DISABLE=true`, and `AUTO_SET_HOSTNAME=true`; each action still
requires the identity and completion checks described below.

An explicitly disabled inventory row remains visible to discovery. It is
excluded from automatic changes, including when disabled during a scan.
Automatic provisioning uses the configured SSH account. A missing file in
the standard Base Config set blocks automatic installation and ZTP disable.
Restore all eight files before retrying. An invalid completion marker needs
operator review. Use **Base Config** for a deliberate new deployment.

### Post-Provision Automation

The three optional actions run in a scan that somebody starts with **Scan**, never
in a scheduled one. **Scan** looks first. When it finds switches that it would change, it
names them, and what it would do on each, and asks once: **Scan and apply** scans again and
sets these switches up, **Scan only** leaves every one as it is. A switch that answers
only after the question is not touched; the next question names it. Before any mutation, NFA
verifies the responding device
identity against the Inventory record. Each action has its own verified completion
state:

| Action | Verified state on the switch |
|---|---|
| Deploy Base Config | `/etc/nfa-base-config.sha256` matches the deployed manifest |
| Disable ZTP | `/etc/nfa-ztp-disabled` and live ZTP state agree |
| Set hostname | The switch calls itself by the name in Inventory |

They are for every IPv4 switch of Inventory that lets NFA in, also for one that has been in
service for years when NFA comes to it: answer **Scan only** in such a fabric if it has shell
files or a ZTP of its own, or switch the actions off for good.

None of them is applied while the ZTP script of NFA still works on the switch;
its row says **ZTP runs**. Scan again when it has finished. A switch whose ZTP script has
failed says **ZTP failed** and is left alone as well: ZTP starts the script again and again, and
switching it off would leave the switch without its configuration. `sudo journalctl -u ztp` on the
switch says why it failed.

The hostname is set with NVUE, without the domain, for NVUE takes none. A switch whose
name differs in capitals or in the domain alone keeps it. NFA does not set it, and says why, when
the name has an underscore, when somebody has staged changes on the switch, and when it is
configured by files, as for Telemetry: the apply would write over them.

NFA 0.1.66 to 0.1.82 left an empty folder `/tmp/ztp-home-*` on a switch each
time it looked at ZTP. Discovery, scheduled or not, removes them once from every
switch whose ZTP is disabled: only folders with that name that are empty and
older than one hour, and not while ZTP runs.

The legacy `/etc/nfa-base-deployed` marker remains compatible, but new work
does not rely on one aggregate marker. A later Base Config manifest change is
not silently rolled out by discovery; deploy it explicitly from **Base
Config**. Failed or unverifiable work stays visible for retry rather than
being marked complete.

Switches that LLDPq provisioned carry `/etc/lldpq-base-config.sha256`,
`/etc/lldpq-base-deployed` and `/etc/lldpq-ztp-disabled` instead. Discovery
treats them as completed, so the first **Scan** after a move to NFA does not
redeploy Base Config or disable ZTP again on those switches. Deploy from
**Base Config** to replace the LLDPq shell files with the NFA ones.

### Inventory Tab

Inventory tracks planned and active device state, including hostname, MAC,
management IP, serial, role, status, and DHCP participation. Administrators
can add/edit/delete rows, bulk import or export CSV, inspect discovered MAC and
reachability, manage static DHCP bindings, and rebuild `devices.yaml` from the
eligible inventory rows. Active rows are written normally; planned rows are
retained as commented entries.

CSV export includes two optional boolean columns, `DHCP` and `Disabled`.
Older files still import. Keep the seventh column when moving disabled
devices to an empty inventory so that they remain disabled.
Save or discard pending edits before rebuilding
`devices.yaml`. The names `summary`, `Created` and `Device-Name` are
reserved for scan results and reports.

When a save reports a conflict, reload and review changes made in other
tabs or through IPAM. API clients must send the complete `bindings` list.
Include its revision to detect concurrent changes. An empty list clears
the inventory. For a rename, include
the prior hostname as `renamed_from`. Include the revision returned by
the DHCP editor when saving pools. Reducing the pool count requires this
revision. If a subnet uses multiple dynamic ranges,
manage that configuration outside this editor to preserve all ranges.

A save is also refused while a device has another address or role in
`devices.yaml` than in Inventory, or is missing there. The message lists all
such devices with both values. Give the rows the values of `devices.yaml`, or
delete a row that is not there, and save again. To keep the Inventory values,
cancel the edits and use **Rebuild devices.yaml**.

Placeholder MAC values can be used until the physical device is known. Saving
DHCP selections writes the guarded desired state; service activation remains
an explicit DHCP Server action. A save is refused when a DHCP-enabled row falls
outside every configured pool or inside a pool's dynamic range; rows with DHCP
turned off are exempt. A row without a MAC stays **Planned** while its **DHCP** box
is ticked. Clear the box for a switch with a fixed address: NFA monitors it from
that save on.

Inventory never writes `dhcpd.conf`. A second DNS server, an option or a rule that
you added there by hand stops a save in the **DHCP Server** tab, not here. Here it
is a subnet or a range that cannot be read, or a file that `dhcpd.conf` includes and
the web server may not read. Every range and every `host` of these files counts as
taken. A switch that has a `host` there already, above the line that includes
`dhcpd.hosts`, is not saved: dhcpd goes by the first one, so remove it from
`dhcpd.conf` first.

The case of a serial number does not matter, neither in the ZTP mapping nor when
Base Config, Upgrade or a deployment checks that a switch is the one in Inventory.

### Handover Tab

Handover supports searching and filtering by fabric, compute plane, lifecycle
and role. **Select All Filtered** selects matching switches. Earlier selections
remain selected across filter changes. Check the count outside the filters
or use **Clear Selection** before a new batch.
Administrators can preview and confirm moves in either
direction between Commissioning and Handed Over. The table records who
changed the state and when.

Lifecycle changes update `tracking.yaml` only. They do not edit
`devices.yaml`, remove switches from collection, or narrow the global Fabric
dashboard.

To inspect either lifecycle group, choose it from
[Analysis Scope](#02g-switch-lifecycle-and-analysis-scope) and open a supported
analysis report. Provision no longer opens a separate Handed Over monitoring
page.

### DHCP Server Tab

Manage the DHCP server for automated IP assignment to new switches:

- **DHCP Pools**: up to 8 pools, each its own card with name, subnet, netmask, dynamic range, gateway, DNS, domain, ZTP provision URL and lease time. Beside the name stands how much room is left, `12 of 40 addresses free`, orange at 0: a new switch gets no address then. One switch can hold two of them, one of ONIE and one of Cumulus Linux, until the first lease ends
- **Interface Selection**: dropdown with detected interfaces and their IPs
- **Current Bindings**: read-only view of the MAC-to-IP reservations currently rendered from `dhcpd.hosts`, with the pool each reservation falls into
- **Service Control**: Start / Restart / Stop buttons with live status indicator. A server that was started here also starts with the host, a stopped one does not; after an installation it is off

Pool 1 is the primary, directly attached pool: its subnet must contain an IPv4
address of the single configured DHCP listen interface. The API enforces this on
every save, including saves made while the DHCP service is stopped, because
`dhcpd -t` performs no network operation and cannot catch it. A save that would
move pool 1 off the listen interface's subnet is rejected.

Pools 2 to 8 are relayed pools: they serve clients in a different VLAN/subnet. A
DHCP broadcast in another VLAN never reaches NFA's untagged listen interface,
so such a pool only works when the gateway/SVI serving that subnet is configured
with a DHCP relay (helper address) pointing at NFA's address. `dhcpd` then
selects the pool by matching the relay's `giaddr` against that pool's sibling
`subnet` declaration.

NFA does not configure and does not verify that relay; it is an external
prerequisite. Each relayed pool card carries a persistent "Relayed pool /
external relay required" callout with the derived NFA target address and an
explicit "Relay status is not verified" label, and never reports a verified
relay state. The pool's `option routers` and the relay's `giaddr` are usually
the same SVI, but the DHCP protocol does not require it and NFA does not force
them to match.

Provisioning is per pool and is switched by the provision URL alone. An empty
ZTP provision URL means that pool advertises none of DHCP option 239
(`cumulus-provision-url`), option 72 (`www-server`) or option 114
(`default-url`). Options 72 and 114 drive ONIE's network-install discovery, so
they are withheld together with 239; otherwise an ONIE device in a
non-provisioning subnet would try to install from the NFA server. A newly
added pool starts with an empty URL, so provisioning is off. Only pool 1 gets a
default provision URL, and only when a fresh native install renders the initial
template (in a new container it is empty); a URL that was emptied explicitly is
preserved by later saves and is never auto-refilled.

`dhcpd.conf` remains the single source of truth. Pools are written as sibling
top-level `subnet` blocks, each preceded by a machine-written marker comment
`#NFA pool name="..."` that carries the pool's display name; a block without
that marker gets a positional name (`Pool-1`, `Pool-2`, ...). Pools are
deliberately not wrapped in a `shared-network`, which would tell `dhcpd` the
subnets share one wire and could hand out a lease from the wrong subnet. The
legacy `shared-network OOB { subnet ... }` wrapper that every pre-multi-pool
installation has is read and unwrapped automatically on the first save. If an
existing `shared-network` block holds more than one subnet, or carries options
at shared-network scope, NFA refuses to rewrite the file and asks for manual
review rather than silently flattening a shape that can carry real same-L2
semantics.

`/etc/dhcp/dhcpd.hosts` is flat: bare `host { ... }` declarations with no
enclosing `group { }` block and no per-host provisioning option. Every
reservation inherits its options from the `subnet` block that contains its
`fixed-address`, so a reservation in a non-provisioning pool correctly gets no
ZTP options. Both save paths (Inventory Save and DHCP Config Save) regenerate
the file when a reservation changes, so an older grouped file migrates to the flat
shape on the first save. A reservation that is not from Inventory, such as that of
a console server, stays as it was written. When NFA writes a reservation for a switch
with the same name or MAC, that one takes its place, and the page says which one it was;
a reservation for its address under another name is refused. A device that NFA only
monitors changes nothing in the file.

Saving is refused when pools overlap; when pool 1 does not contain a
listen-interface address; when a pool's dynamic range covers its gateway, the
provisioning server address or one of its own reservations; when a DHCP-enabled
reservation falls outside every pool or inside a pool's dynamic range; or when a
pool that still has DHCP-enabled reservations is removed. Records with DHCP
turned off in Inventory are exempt from the reservation checks, since
monitored-only supplements legitimately live outside the pools. Error messages
name the affected pools and hostnames. The same reservation checks run on
Inventory Save and on DHCP Config Save.

Pool 1 cannot be removed. Removing an extra pool does not revoke leases already
handed out from it: a client keeps its address until the lease expires and then
finds nothing. If that subnet's range had been added to the Discovery Range by
hand, it must be cleaned up manually, as must the relay/helper configuration on
the gateway.

A new installation writes one pool, for the network that the server itself is in: its mask,
the router that the server uses there, and up to 40 addresses near the end of that network for
switches that nobody has entered yet. Gateway, DNS server and domain may stay empty, and are then
not sent. The server does not start before somebody presses **Start**. A DHCP server with a
`dhcpd.conf` of your own needs the line `include "/etc/dhcp/dhcpd.hosts";` in it for the
reservations of Inventory, and option 239 with `http://<nfa>/cumulus-ztp.sh` for ZTP.

Only the first pool's subnet feeds the default Discovery Range. To scan
multiple pools, enter all desired ranges in the Discovery Range field,
separated by commas. The combined limit is 1500 targets.

Not supported in this release: configuring the relay on the gateway from NFA,
multiple DHCP listen interfaces or 802.1Q trunk mode, several IP subnets on the
same L2 (ISC `shared-network` semantics), IPv6 (`subnet6`), and a per-pool
discovery range.

Native installs can serve DHCP directly. NFA up to 0.1.80 left the service
enabled after an installation, and it gave out addresses from the next restart
of the host on. An update names a DHCP server that runs without an interface set
here and leaves it running; **Stop** turns it off for good. Docker deployments must use the
explicit Linux host-network provisioning mode described in [Docker DHCP/ONIE
provisioning](DOCKER.md#dhcponie-provisioning); normal bridge-mode containers
keep DHCP disabled.

### ZTP Tab

Manage the Zero Touch Provisioning script (`cumulus-ztp.sh`):

- **SSH Key**: generate, import, or copy the public key used for provisioning
- **Quick Settings**: target OS version, default password, and under **Image server IP** the address of this NFA server as the switches reach it. The script gets the serial mapping, the configurations and the images from there over plain HTTP; a web server of your own in that field has no mapping, and a redirect to HTTPS stops the script as well
- **Apply to Script**: auto-generates full ZTP template or updates existing script via regex
- **OS Image**: upload/delete Cumulus Linux `.bin`, `.img`, or `.iso` images for ZTP OS upgrades. An upload takes up to 2 GB; copy a larger image into `/var/www/html/provision-uploads` on the server and reload the page. When an OS upgrade is started, generic ONIE serving aliases (`onie-installer-x86_64`, `onie-installer-x86_64-mlnx`, `onie-installer`) are auto-created/refreshed in the web root pointing at the selected image, so ONIE's HTTP waterfall discovery finds it across Spectrum platforms
- **A switch without Cumulus Linux**, which comes with ONIE alone: NFA does not install it by itself. At its console, `onie-stop` and then `onie-nos-install http://<nfa>/cumulus-linux-5.14.0-mlx-amd64.bin`, with the image of **Use for ZTP**; ZTP does the rest when it has started
- **Serial Mapping**: map device serial numbers to inventory identity for ZTP
- **Generated Configs**: upload, synchronize and delete generated per-switch NVUE YAML configurations. A file stays when its switch is removed from Inventory, and ZTP gives it to the next switch with that name; **Del** beside its name removes it
- **Script Editor**: collapsible Monaco-style editor with Reload/Save

Serial Mapping opens for editing after it loads successfully. If another
operator saves first, copy your edits, reload the table and review the new
rows before saving again. Complete a partial row or remove it explicitly.
A unique existing YAML file determines the exact spelling of the hostname.
When uploading a config after creating a mapping, match the saved name
exactly. API clients must pass the `revision` from `get-serial-mapping`
with `mappings` to `save-serial-mapping` and use the returned revision
for the next change.

A new name or serial number has to agree with Inventory, the mapping and the
name of an existing config file. An older row that does not agree blocks only
its own change, not a save of other rows, here and in Inventory. A comment
after a hostname makes switches refuse the whole `serial-mapping.txt`. The
table still loads such a file and names the lines; the next **Save** writes it
without the comments.

The script has a separate revision. Send the `revision` from `get-ztp-script`
or the `ztp_script` object in `load-ztp-tab` with `content` to `save-ztp-script`,
including when selecting an image. Use the revision in the save response for
the next edit. On a conflict, copy unsaved edits before reloading. A failed
reload blocks Apply and Save. When changing releases, use **Use for ZTP**
to choose between matching images. If both the upload folder and the web
root contain a regular file with the same name, their contents must agree.

The ZTP script handles: OS version check + upgrade, password change, sudo fix, SSH key installation,
and the generated configuration of the switch.

The target release is one for all switches. A new switch with an older release is upgraded to it, and
one with a later release is taken down to it, but not below what its model needs: the script has the list
of NVIDIA, [Minimum Cumulus Linux Release for Each Switch Model](https://docs.nvidia.com/networking-ethernet-software/knowledge-base/Support/Support-Offerings/Minimum-Cumulus-Linux-Release-for-Each-Switch-Model/),
as it stood on 2 January 2027. The SN4600C is missing there and has 5.1.0, from NVIDIA's
[What's New in Cumulus Linux 5.1](https://docs.nvidia.com/networking-ethernet-software/cumulus-linux-51/Whats-New/).
An older release than that starts such a switch without its ports, and the installer does not object. The switch keeps the release that it came with, and the output of ZTP says why
(`sudo journalctl -u ztp`): `SN5610 needs 5.13.1 or later: it keeps 5.14.0 and is not taken down to 5.9.3`. A model that is
not in the list, such as the SN5640, is not taken down either. Such a switch gets its configuration where its
release takes it: NVUE refuses the whole file for one name that it does not know, and some have moved (`service syslog` of
5.9 is `system syslog` in 5.13, the addresses of an interface stand elsewhere since 5.15). ZTP says so and tries
again until there is a configuration for that release.
The ZTP tab names the models beside the target release. This follows the list and the packages of NVIDIA and was not
tried on a real switch of these models.

Since Cumulus Linux 5.9 `cumulus` is an account of NVUE, with the factory password until NVUE is told
another one. On a switch without a generated configuration the script tells it, so that the next
`nv config apply` leaves the password alone. A configuration decides itself:

- With an account under `system aaa user` it is applied as it is. If `cumulus` has keys there
  (`ssh authorized-key`), or in NVUE already, and that of NFA is not among them, the script adds
  it as `nfa`, for NVUE writes only the keys it knows.
- Without any account NVUE would delete `cumulus`, its home and its keys. The script keeps the
  account, with the password and the key of Quick Settings.
- `cumulus` without a `hashed-password`, or with `'*'`, which is how `nv config show` prints every
  password: NVUE would leave the account without a password or lock it for one. A saved `startup.yaml`
  has the password of the factory until NVUE was told another one. In all three cases the script keeps the
  password of Quick Settings. Another account needs its hash in the file (`openssl passwd -6`).

`nv config show` prints every key as `*` too, and NVUE refuses a whole file with such a key.

**Upload** and **Sync** name these files. **Re-deploy** on a running switch changes nothing there
and says what to add to the file, also where NVUE does not answer whether it knows the account;
where only the password is missing, it applies the file and the switch keeps the password that it has.

`/cumulus-ztp.sh` is served without login, as ZTP requires. **Save** therefore
stores the `cumulus` password as a SHA-512 crypt hash, not in clear text:

```text
echo 'cumulus:$6$<salt>$<hash>' | chpasswd -e
```

The hash is produced inside NFA with `openssl passwd -6`. It can still be
attacked offline by anyone who can fetch the script, so choose a strong
password (at most 128 characters). If the hash cannot be produced, the script
is not saved and the message begins `ZTP script was not saved:`. The same
happens when the `cumulus` line ends in `chpasswd -e` and its value is not a
crypt hash; the message then continues
`"chpasswd -e" needs a crypt hash for cumulus; remove -e to have a clear-text password hashed on save`.

- **Quick Settings** no longer shows the stored password. The line under the
  field says whether it is `stored as a hash`, still `in clear text`, or
  missing from the script. Leaving the field blank keeps the stored password;
  typing one replaces it. For a script without a password line, a generated
  template uses the built-in default when the field is blank, so type a
  password of your own. A typed password reaches the script only through
  **Apply to Script**. **Save** without it stores the script that is in the
  editor, keeps the typed password in the field and reports
  `ZTP script saved, but the typed password was NOT applied: click Apply to Script, then Save`.
- **Scripts saved by LLDPq 4.2.x** continue to work and still
  carry the password in clear text until **Save** is pressed once; the
  password need not be typed again. Check with
  `curl -s http://<nfa>/cumulus-ztp.sh | grep -n chpasswd`: the line has to
  end in `chpasswd -e`. A script that was never saved serves the packaged
  template with the built-in default password in clear text until then.
- **Device upgrades** started from a hashed script use a hook that carries
  the hash. Started from a clear-text script, the hook published under
  `/provision-uploads/ztp-artifacts/` carries the password in clear text, so
  save the script once before starting an upgrade.
- **After a rollback to an LLDPq 4.2.x image** a hashed script is still served to
  switches unchanged. The 4.2.x page cannot change that password line with
  **Apply to Script** (a typed password is silently not applied); where it
  offers to regenerate the template, a blank password field writes the
  built-in default in clear text. It also refuses to start a device upgrade
  with `one literal cumulus password is required`: edit the line in the
  script editor back to `echo 'cumulus:<password>' | chpasswd` and save.

To verify on a switch after ZTP:
`sudo getent shadow cumulus | cut -d: -f2 | cut -c1-11` begins with `$6$`, and
`sudo chage -l cumulus | head -2` must not ask for a password change. `$y$j9T$isY/` is the
factory password (`$y$` alone is not: `passwd` writes that too). NVUE puts it back with the
next `nv config apply` or restart where `sudo grep -c isY/MpDAcSdgMppnXeMtf0 /etc/nvue.d/startup.yaml`
prints 1, also while another one still works: the script was saved by a release before 0.1.89
and not applied again. `nv set system aaa user cumulus password`, which asks for it,
`nv config apply` and `nv config save` tell NVUE another one. Not on a switch that is configured by
Linux files: it prints 1 as well, and the apply would write over them. `passwd` tells NVUE and applies
by itself; to change the password there, put `PASSWORD_NVUE_SYNC=no` into `/etc/default/nvued` first.

### Upgrade Tab

The list has the filters of **Handover**: name, address or role, fabric, compute
plane and handover status. **Select All Candidates** and the box in the header take
the rows that are shown. A switch that was chosen before stays chosen when a filter
hides it; the line beside the filters counts these, and **None** clears them all.

Refresh Candidates retains a selection only when the name, address and
inventory identity still match. Check the target list in the confirmation
dialog. Upgrade, Base Config and NVUE Re-deploy compare the selected MAC
and serial number with current inventory before queuing work. Refresh and
select again if a device has been replaced.
Refresh any Provision tab opened before this update. API clients starting
queued deployments must include the selected `expected_mac` and
`expected_serial` values from the device list, or the corresponding
`binding_mac` and `binding_serial` values from Discover as those fields.
At least one must identify the device.

Run **Precheck** for each selected switch. API clients must copy each
successful result's `precheck_revision` into the corresponding device in
`upgrade-start`. Rerun Precheck after changing the target, server, image
or Base Config selection. When deploying Base Config after the upgrade,
all standard files must be present and nonempty. A change to the files
after queuing stops deployment. Check the switch before retrying.

Two switches that stand for each other do not go at the same time, whatever the batch size: the
servers behind them would have no network. They are the two of an MLAG pair, by what `clagd` of both
says, and those that have an Ethernet Segment in common (EVPN multihoming), by what FRR of each says;
a segment can have more than two. Precheck names them among the chosen switches. Where `clagd` or FRR
of a switch gives no answer, Precheck says so: choose it and its peer one after the other.

Of an MLAG pair the secondary switch goes first, as in NVIDIA's guide: the roles change once then. The
second one waits until the first has its new release, and until it sees the first again and has no bond
up alone that both had before: after a start `clagd` and FRR hold the bonds down for three minutes, and one
can have no link any more with the new release. A server that is off has no link on either and holds up
nothing. The queue goes on with other switches meanwhile. When the first is not back 15 minutes after its
own upgrade, the second is not touched and the row says why. Precheck also names what is up on one switch
of a pair alone, and a pair without its peerlink: there an upgrade takes the network away. No upgrade of real
switches was tried with this.

The worker skips installation when the switch has already reached its
target version. After reboot it checks the responding switch against the
selected identity and the current inventory before advancing the queue.
If an interrupted NVUE replacement has an unknown outcome, check the
running configuration before explicitly requesting another deployment.

Upgrade is intended for already-running Cumulus switches; ZTP remains the
workflow for new devices. Administrators select an uploaded target image,
target version, batch size, and candidate switches before running prechecks
and starting the persistent, resumable queue. The image-server address defaults
to **ZTP → Quick Settings** or the detected server, and can be overridden for
this upgrade without changing ZTP/DHCP settings. IPv4 and IPv6 management targets
are supported; see [IPv6 support](#03c-ipv6-support) for server-address examples
and network prerequisites.

The workflow stages each switch's `/etc/nvue.d/startup.yaml` with the image for
restoration by the new OS. A separate upgrade hook restores SSH access without
applying generated NVUE configurations. NFA verifies the installed version
and can optionally deploy Base Config after verification. It can stop the queue
on the first failure, cancel queued work, and resume after service/container
restart from persisted job state. IPv6 upgrades require the saved static
management configuration described in [IPv6 support](#03c-ipv6-support).

For devices selected by an IPv4 address, the existing SSH, `nv config save`,
`onie-install -t /etc/nvue.d/startup.yaml` and reboot flow is retained; the new
static-IPv6 recovery checks do not apply. The separate access-only upgrade hook
applies to **both IPv4 and IPv6**: it restores the configured SSH key, cumulus
password and sudo access without fetching or applying generated NVUE configs.
Optional Base Config deployment still runs after version verification. This
does not change the full ZTP workflow used to provision new devices. Automated
regression tests cover the IPv4 path; a real switch reinstall has not yet been
validated for these changes.

Jobs saved by older NFA versions with a full provisioning script cannot start
additional devices after this update; create a new job for the remaining
devices. Already-dispatched devices continue to be monitored, and their pinned
artifacts are retained. NFA does not automatically relaunch an uncertain old
installation with the previous provisioning script.

### Base Config Tab

Deploy standard switch tools and configs to selected devices:

- **Device Selector**: grouped by role, with checkboxes, search, All/None
- **Files deployed**: `bash.bashrc`, `motd.sh`, `tmux.conf`, `nanorc`, `cmd`, `nvc`, `nvt`, `exa`
- **What it replaces**: `/etc/bash.bashrc`, `/etc/profile.d/motd.sh`, `/etc/tmux.conf` and `/etc/nanorc`, the same files of
  `cumulus`, its `.profile`, and its `.bash_login` goes. The first deployment keeps each of them beside it as
  `FILE.before-nfa`: look there for an automatic logout or a banner that your site asks for. Releases before
  0.1.89 kept none
- **Parallel deploy**: 20 concurrent SSH/SCP workers
- **Progress table**: per-device OK/FAIL status
- **ZTP disable** option after deploy

The page requests all eight files. A missing file stops the job before
transfer. The job records the inventory MAC and serial at submission.
If the recorded identity changes before the worker runs, review the
new target and start a fresh job.

### Full ZTP Workflow

```
New switch powers on
  → DHCP assigns IP (from the matching dhcpd.conf pool + dhcpd.hosts bindings)
      - Pool 1 answers clients on the listen interface's own subnet
      - Pools 2-8 answer only requests forwarded by an external DHCP relay,
        selected by the relay's giaddr
      - ZTP options (239, 72, 114) come only from pools that have a
        provision URL
  → ZTP script runs automatically (cumulus-ztp.sh):
      - Check/upgrade OS version (onie-install if needed, and never below what the model needs)
      - Change default password
      - Configure passwordless sudo
      - Install SSH public key
      - Apply and save the generated configuration, or tell NVUE the password
  → Discovery scan detects device:
      - Ping OK → reachable
      - SSH key auth OK → Provisioned
      - Verify serial/MAC/IP identity against Inventory
      - Started with Scan, once its question is answered: run each enabled, incomplete post-provision action:
          - Deploy and verify Base Config manifest
          - Disable and verify ZTP state
          - Set and verify hostname target
  → Device fully configured
```

## [15] Ansible Integration

NFA's Ansible features (Fabric Editor, Fabric Config, Fabric Migration,
Fabric Deploy, VLAN/VRF reports and Fabric Exit) are designed for a specific
**Cumulus Linux NVUE automation structure**. They are not a generic Ansible UI.
The Ansible menu is automatically hidden when `$ANSIBLE_DIR` is not configured.

**Core NFA features (LLDP, monitoring, search, tracepath, telemetry, provisioning) work without Ansible.**

### Required Directory Structure

```
$ANSIBLE_DIR/
├── inventory/
│   ├── inventory.ini              # or hosts (INI format, standard Ansible)
│   ├── host_vars/                 # per-device YAML configs (standard Ansible)
│   │   ├── leaf-01.yaml
│   │   └── spine-01.yaml
│   └── group_vars/
│       └── all/
│           ├── sw_port_profiles.yaml   # port profile definitions
│           ├── vlan_profiles.yaml      # VLAN profile definitions
│           └── bgp_profiles.yaml       # BGP profile definitions
├── playbooks/
│   ├── diff_switch_configs.yaml                # compare running vs intended config
│   ├── deploy_switch_configs.yaml              # push config to devices
│   └── generate_switch_nvue_yaml_configs.yaml  # write the NVUE files below
├── files/
│   └── generated_config_folder/   # Generate leaves <device>.yaml (NVUE) here, Validate reads it
├── backups/     # made by the deploy playbook: <run>/<host>-result.json, see below
├── roles/       # optional (variable extraction for editor autocomplete)
└── templates/   # optional (Jinja2 template scanning)
```

### Feature Dependencies

| Feature | Required Files | Notes |
|---------|---------------|-------|
| Fabric Editor (file browser + git) | `$ANSIBLE_DIR` set | Needs an `inventory/` folder, the rest is free |
| Fabric Config (edit device configs) | `inventory/host_vars/{device}.yaml` | Standard Ansible layout |
| VLAN/Port profile management | `group_vars/all/vlan_profiles.yaml`, `sw_port_profiles.yaml` | See YAML key requirements below |
| BGP profile management + route leaking | `group_vars/all/bgp_profiles.yaml` | See YAML key requirements below |
| Fabric Migration (bulk assign/migrate profiles) | `inventory/host_vars/`, `sw_port_profiles.yaml`, generate/diff/deploy playbooks | Edits intent first; switch changes occur only in Deploy |
| Diff (compare running vs intended) | `playbooks/diff_switch_configs.yaml` | Playbook name is hardcoded |
| Deploy (push config to device) | `playbooks/deploy_switch_configs.yaml` | Playbook name is hardcoded |
| Generate (write the NVUE file of each device from its variables) | `playbooks/generate_switch_nvue_yaml_configs.yaml` | Playbook name is hardcoded |
| VLAN Report, VRF Report | `group_vars/all/*.yaml` + `host_vars/` | Show VLANs, port profiles, VRFs and BGP profiles, and create, edit, assign and delete them |

### The account that runs the playbooks

Generate, Diff and Deploy run as the account that installed NFA, `nfa` in the
container: from a page as well as in the nightly scan. They use its SSH key, the
one that Setup distributes to the switches, its `~/.ansible` and the host keys
it knows. What works in a shell of that account works on the page:

```bash
cd ~/my_ansible_project
ansible-playbook playbooks/diff_switch_configs.yaml -l SWITCH
```

`Permission denied (publickey)` in the job log means that the project logs in
with another name than NFA does. Give the key to that login as well
(`ssh-copy-id LOGIN@SWITCH`, as the account of NFA), or set `ansible_password`
in the inventory; `sshpass` is installed. For `Host key verification failed`
answer `ssh LOGIN@SWITCH` once, or set `host_key_checking = False` in the
project's `ansible.cfg`.

Up to 0.1.82 the pages started the playbooks as the web server. A key, a vault
password or a `known_hosts` that you gave to `www-data` for them, or to `root`
in the container, is no longer used: the account of NFA needs its own. An
`ANSIBLE_...` variable belongs into `/etc/environment`; in the container `-e`
puts it there.

The pages themselves save in the project as the web server (`www-data`). What
they saved goes to the account of NFA before each run, and the group keeps the
right to write. The installer and **Setup → Integrate Ansible** give `www-data`
the rights it needs. Runs in `backups/`, private keys and a private vault password
that `ansible.cfg` names stay private. Owner and group of the project stay as they are. Its `.git`
keeps its owner, too, and the group of a team that shares the project; where nobody does, it has
the group of the web server. A project of
somebody else has to be opened to both accounts. In a shell of the account of NFA, here `nfa`:

```bash
sudo setfacl -m u:www-data:x,u:nfa:x /home/OWNER    # when that home is closed
sudo -u OWNER bash -s DIRECTORY www-data < ~/nfa/open-project.sh
sudo -u OWNER bash -s DIRECTORY nfa < ~/nfa/open-project.sh
```

### From a save to the switch

A save on these pages changes the files of the inventory only. **Generate** writes
the configuration of a switch from them, **Diff** compares it with the running one,
**Deploy** sends it. Fabric Config and Fabric Deploy ask before a Deploy whose
generated file is older than the variables or the templates, and **Diff**,
**Validate** and **Config Scan** say it with their result. A scan calls no device
synchronized whose file is old, and the page none whose file was generated again
since the scan, with other content, and not deployed from this browser. When somebody
has generated again since your Diff, the question before the Deploy names the devices,
also when the Diff was on another of these pages in the same browser tab.

A VLAN or a port profile belongs to the fabric: a change of it reaches every device
that has it. The page names these devices, and each of them needs Generate and Deploy.

**Validate** checks the generated files of the chosen devices and compares them with
those of all other devices of the inventory. A system MAC, or a loopback IP that is a
router ID or a VTEP address, is an error when another device has it as well. A shared
loopback IP beside an address of its own, such as that of a rendezvous point, is a
warning. One device with another L3VNI for a VRF than the rest is an error; two groups
of devices can be two fabrics and get a warning. Two things that NVUE refuses when the
configuration is applied are errors as well: a VNI that is used twice on a switch, and a
member of a bond that is in a bridge or a VRF itself.

A save is refused, and nothing is written, when a switch or the fabric cannot use it:

| Where | What is refused |
|-------|-----------------|
| VLAN | a VRF that one of its devices does not have; another VRF, or no address, while a DHCP relay of a device uses its SVI; an even IP without an odd IP, or an odd one without an even one; addresses in different subnets, or without a prefix length; the VNI of an L3VNI; the VLAN ID of an L3VNI that its device has |
| Delete or unassign a VLAN | when a port needs it as its access VLAN or as the untagged VLAN of its trunk |
| VRF | a name of more than 15 characters, or that of a port, a bond or another interface; the VLAN ID or the VNI of a VLAN for servers, also a VLAN ID that `vxlan_int` in `group_vars` gives it; assigned, a VLAN of its L3VNI that the device has for servers |
| Bond | the name of a port or a VRF of the device; a member that is an uplink or in the MLAG peerlink, carries subinterfaces or is broken out |
| Port or subinterface | a VLAN profile on an uplink; an address of another port, or one in the subnet of a VLAN of the switch; a breakout that is taken away while its ports are configured, or given to a member of a bond |
| Fabric Exit peer | an address outside the subnet of the local IP, unless its peer group has `multihop_ttl`. Without a prefix length the local IP is a /31, with IPv6 a /127 |
| Another name, or a deletion | of a profile, while its name stands in a file that NFA cannot write (a key that is there twice, a tab), or while NFA may not read the file of a device; the deletion of a VLAN, port or BGP profile, and a change of a peer group's name, also while the name stands in a file that is no valid YAML; of a peer group that a peer, an override or a listen range of a device names |
| The first VLAN, port profile or BGP profile of a project | while another file has the others, or `group_vars/all.yml` the variables of all devices: Ansible would read the new file instead. When only the port profiles stand elsewhere, a VLAN is created without its own |
| What a device has from `group_vars` | the first VRF, VLAN profile, port, bond or DHCP relay in its own file: that file would replace the list of the group as a whole. The answer names the file of the group, where it can be added |
| A device with a folder `host_vars/<device>/`, or a file there without an extension or with `.json`, or with both `.yml` and `.yaml` | each of them, not only the first: Ansible does not read the file that NFA writes beside it, or no longer the other one |

What is in the inventory already is not refused: an edit is checked for what it changes,
the addresses of a VLAN as a whole. A file of a group that NFA may not read, a vault for
example, holds up nothing: the answer to a new VRF, another name or a deletion names it.

VLANs, VRFs and ports in `group_vars` count for every device of the group. NFA reads the
groups from `inventory/inventory.ini` or `inventory/hosts`, with the order of Ansible: a
child group over its parent, then `ansible_group_priority`, then the last by name. Without
such an INI file, and for a device that the file does not name, it does not know the
groups. An edit that these devices may not be able to use is saved then, and the answer
says it. VLAN Report marks a VLAN that such a group lists, and Delete warns of it: the
deletion takes it from the group as well. A folder in `host_vars` that is no device of the inventory, with old switches for
example, does not count for a VLAN; a port profile or a peer group that a file in it names
is still in use. The page of a device in Fabric Config names the file that its
VRFs, VLANs, DHCP relays, ports and bonds come from when that is one of a group; they are
changed in that file, in Fabric Editor. VRF Report counts the devices that have a VRF in
their own file, and names the VRFs of groups above its table. Where the L3VNI of a VRF is
not the same on all of its devices, it shows each number with them. It counts as infrastructure what the list `infra_vrfs` in
`group_vars/all/bgp_profiles.yaml` names, `default` alone without one, and every other VRF as
a tenant.

Comments, anchors and merge keys (`<<`) stay in the files. A port that is written as
another one (`*server`) is written out when it is edited alone.

### Playbook output NFA reads

Fabric Deploy does not infer per-device results from the PLAY RECAP alone: a
host that was skipped as unreachable, or whose batch never started, also ends
with `failed=0 unreachable=0`. The page reads the summary the playbooks print.
The summary must appear in the job log on lines of its own, not JSON-escaped
inside one line: set `callback_result_format = yaml` in the project's
`ansible.cfg`. `stdout_callback = debug` does it as well where the collection
`ansible.posix` is installed; the container does not bring it. A box title is
a line of the form `║ <TITLE>: ║`.

- `playbooks/deploy_switch_configs.yaml` prints `║ DEPLOY SUMMARY: ║`, then
  `TOTAL: <n>` (all targets, including failures and unreachable switches),
  `Deployed: <n>` and, when not zero, `Failed: <n>` and `Unreachable: <n>`;
  then `║ FAILED SWITCHES: ║` with one `✗ <host>: <reason>` line per host and
  `║ UNREACHABLE SWITCHES: ║` with one `⚠ <host>` line per host. The listed
  names must add up to the counts.
- `playbooks/diff_switch_configs.yaml` prints `║ CONFIG DIFF SUMMARY: ║`, then
  `TOTAL: <n>` (the hosts the run targeted), `With changes: <n>` and, when not
  zero, `Unreachable: <n>` and `No diff result: <n>`; then
  `║ UNREACHABLE SWITCHES: ║` and `║ SWITCHES WITHOUT DIFF RESULT: ║` with one
  `⚠ <host>` line per host, and `║ SWITCHES WITH CHANGES: ║` with one
  `✗ <host>: <n> changes` line per host. When `TOTAL` is smaller than the
  number of devices the page asked for, the page reports the others as not
  targeted by the diff playbook (not checked) and names the devices that have
  no PLAY RECAP line.

- `playbooks/deploy_switch_configs.yaml` also leaves a
  `backups/<run>/<host>-result.json` for each host it reaches, with `host`,
  `playbook: deploy`, `status` (`applied`, any other value is a failure),
  `finished_utc` (UTC, `YYYY-MM-DDTHH:MM:SSZ`) and `changed`: only a result
  with `changed: true` becomes "Config deployed" on the Timeline. `msg` is the
  text shown there, `nvue_rolled_back: true` a failure. The port bounce of
  Fabric Migration needs these files, too.

Two older forms are read as well: a diff `TOTAL` that counts only the compared
hosts (`No changes` plus `With changes`) with the unchecked ones listed on top,
and a summary of the whole group that lists the devices outside the run as
unreachable.

A project whose playbooks do not print these boxes can still run Generate,
Diff and Deploy from the page and read the raw log, but the page reports no
per-device result: a deploy leaves every pending mark as it is, Diff opens no
result window and **Config Scan** changes no mark. The nightly
`fabric-scan-cron.sh` validates the diff summary before publishing. It requires
a positive `TOTAL`, a `With changes` count, matching device lists and a
`PLAY RECAP`. A missing or inconsistent summary leaves the previous cache
intact. The scan keeps earlier pending marks for unchecked devices unless a
later successful deploy cleared them.

### Fabric Migration

The admin-only **Fabric Migration** page bulk-assigns a first
`sw_port_profile` or migrates existing profile assignments across selected
devices:

1. select devices and load eligible ports/bonds
2. filter by current profile, description pattern, peer shape, rack/SU and
   optional active P2P-design facets
3. map source profiles (or unassigned ports) to target profiles
4. run a server dry-run, review the plan, and write only the guarded
   `host_vars` intent
5. Generate, Diff and Deploy through the configured Ansible playbooks, then
   verify live bridge VLAN/fabric-table state

L3 interfaces, ports with sub-interfaces, fabric uplinks, bond members, breakout
parents and management interfaces are excluded from profile migration. One that has
become such a port after the page was loaded gets no first profile either: Apply
skips it and says why. A fabric uplink is a port the
role renders as a BGP unnumbered neighbor (an interface-name peer in
`vrfs.<vrf>.bgp.peers`, in a peer-group of the VRF's `bgp_profile` from
`group_vars/all/bgp_profiles.yaml`, or in a per-host peer-group override) or
an `mlag.peerlink_members` entry. Such ports are not offered in Assign mode,
the server refuses to set a profile on them (removing one stays possible) and
refuses the port bounce for a plan that contains one. For each host, NFA checks
`inventory/group_vars/<group>/vrfs.yaml` and `mlag.yaml` in its direct
groups, their parents and `all`. The same names ending in `.yml` also work.
Each host-level key overrides its group values. Conflicting inherited
definitions block migration. **Fabric Config** still opens such a device: it
shows one of the definitions and a warning. Keep VRFs and MLAG in these named
files.
Definitions in other files can leave uplinks unprotected. Plans are saved for
audit/rollback; rollback uses drift guards and reverses both migrations and
first-time assignments. Selection patterns are stored server-side and shared
by project administrators; a list that another one has changed meanwhile is not
overwritten.

An optional post-deploy bounce performs `ifdown`, waits seven seconds, then
performs `ifup` only on the ports in the applied plan, and only on switches
that the same Deploy run applied. The deploy playbook exits 0 when it skips an
unreachable switch, so NFA reads the per-host result the playbook records:
`backups/<run>/<host>-result.json` with `host`, `playbook: deploy`,
`status: applied` and a `finished_utc` (UTC, `YYYY-MM-DDTHH:MM:SSZ`) that is
within the time window of the run. The result directory must be new for this
deploy. NFA records existing directory names before starting Ansible to exclude
receipts from earlier jobs, even in the same second. A switch without such a result is named
on a `NOT DEPLOYED` line of the job log, its ports are not bounced and the job
ends with exit code 3. If the run recorded no result for any selected switch,
NFA cannot tell an unreachable fabric from a project whose deploy playbook does
not write these files: the log says so, no port is bounced and the job also
ends with exit code 3. Such a project gets no port bounce until its deploy
playbook writes the result files. A Deploy that ends with a failure runs no
bounce: the job log says so and names, on one `NOT BOUNCED` line per switch,
the ports that were not bounced and the deploy result of that switch. If the
run recorded no deploy result for any selected switch, the log says that it
cannot tell which switches were deployed and lists the ports without calling
the switches unreachable.

### YAML Key Requirements

The profile YAML files must use specific top-level keys and structures:

**`sw_port_profiles.yaml`** — top-level key: `sw_port_profiles`
```yaml
sw_port_profiles:
  SERVER_A:
    description: "Servers of tenant A"
    sw_port_mode: access
    access_vlan: 100
    stp_bpduguard: true
    stp_portadminedge: true
  HYPERVISOR:
    sw_port_mode: trunk
    trunk_untagged: 1
    trunk_allowed_vlan_list: [100, 101]   # or trunk_allowed_vlan_all: true
    ...
```

**`vlan_profiles.yaml`** — top-level key: `vlan_profiles`
```yaml
vlan_profiles:
  TENANT_A:
    vrr:
      state: true
    vlans:
      100:
        description: "Production"
        vrf: VRF_A
        l2vni: 100100
        vrr_vip: 10.1.0.1/24
        even_ip: 10.1.0.2/24
        odd_ip: 10.1.0.3/24
        ...
vxlan_int:
  VRF_A: 4001                    # VLAN of the L3VNI interface
```

**`bgp_profiles.yaml`** — top-level key: `bgp_profiles`
```yaml
bgp_profiles:
  TENANT_A:
    l2vpn_evpn_af:
      enable_evpn: true
    peer_groups:
      External:                    # name "External" is auto-detected (no tag needed)
        description: "External-Connections"
        peers:
          10.0.0.1:
            description: "ISP-1"
            remote_as: 65000
      Upstream_BGP:                # custom name requires fabric_exit tag
        fabric_exit: true
        description: "WAN Uplinks"
        peer_type: external
        peers:
          10.0.0.5: {}
    ipv4_unicast_af:
      route_import:
        from_vrf:                  # route leaking structure
          - VRF_SHARED
  VxLAN_UNDERLAY_LEAF:             # profiles with "UNDERLAY" in the name are filtered out
    ...
```

**`host_vars/<device>.yaml`** — one device, the names refer to the profiles above
```yaml
lo_ip: 10.255.0.11/32
bgp_asn: 65101
vrr_ip: odd                      # this switch takes odd_ip of a VLAN, its pair even_ip
vtep:
  state: true                    # offered on the Fabric Exit page
vlan_templates: [TENANT_A]
vrfs:
  VRF_A:
    l3vni: 104001
    bgp:
      bgp_profile: TENANT_A
interfaces:
  swp1:
    description: "server-01"
    sw_port_profile: SERVER_A
bonds:
  bond4:
    bond_members: [swp4]
    sw_port_profile: HYPERVISOR
    evpn_mh_id: 4
evpn_mh:
  sysmac: 44:38:39:BE:EF:AA
  df_preference: 10000           # odd, 40000 is even: counts without vrr_ip
```

Key conventions used by NFA:
- **Fabric Exit peer groups** — shown on the Fabric Exit page for external BGP peer management. Two ways to mark a peer group:
  1. Name it `External` (auto-detected, no extra config needed)
  2. Add `fabric_exit: true` to any peer group with a custom name (e.g. `Juniper_Underlay`, `WAN_Peers`)
- Profiles with `UNDERLAY` in the name — automatically excluded from user-facing lists
- `ipv4_unicast_af.route_import.from_vrf` — used for inter-VRF route leaking management
- The `fabric_exit` key itself is ignored by Ansible (the role never reads it). NFA uses the mark (the tag or the
  name `External`) in two places: the Fabric Exit page, for the peer groups it lists and the group a new peer joins,
  and **Fabric Config**, which refuses to delete a subinterface while a Fabric Exit peer (listed in a marked group
  of the VRF's `bgp_profile`, or saved in `host_vars` as a member of one) lies in that subinterface's subnet. Delete
  the peer on the Fabric Exit page instead: that removes the peer and the subinterface together.
- **Where Fabric Exit saves a peer** — **Add External Peer** writes the subinterface and the peer into the device's
  `host_vars` only: `vrfs.<vrf>.bgp.peers.<address>` with `peer_group` set to the marked group of the VRF's
  `bgp_profile`. The role renders that entry as a neighbor of the group. `bgp_profiles.yaml` is not written and the
  VRF keeps its profile. A profile without a marked peer group is refused: name one of its peer groups `External`
  or add `fabric_exit: true` to it first. Peers listed under a marked group in `bgp_profiles.yaml` (as in the
  example above) are still shown and editable; such an entry belongs to every device and VRF that uses the profile,
  so Save and Delete name the others and ask for confirmation.
- **Interface and Local IP of a peer** — the device's own end of the link: a subinterface or port in the subnet of
  the peer, or the SVI of a VLAN from `vlan_unique` or the device's `vlan_templates`, with the address of its side
  of a pair (`vrr_ip`, else `mlag.priority`, else `evpn_mh.df_preference`). Only a subinterface is changed on this page.
- **Fabric Exit interface lists** — in **Add External Peer** the parent
  interface list comes from the device's `host_vars` `interfaces` keys (`swpN`
  and breakout children `swpNsM`), not from the live switch. Breakout parents
  (ports with a `breakout` key) and bond members
  (`bonds.<name>.bond_members`) are left out. Declared ports are listed under
  *In inventory*, the remaining `swp1`-`swp16` under *Not in inventory*; a
  device that declares no `swp` port gets the fixed `swp1`-`swp16` list. In
  **Edit External Peer** a peer on a subinterface (`swpX.VLAN`) can be moved
  to the same VLAN on another port: saving removes the old subinterface from
  `host_vars` and writes the new one with the same address and VRF.
  Subinterfaces that already exist are not offered, the VLAN ID cannot be
  changed there (delete and re-add the peer), and a peer on `lo` or on a
  direct interface address keeps its single entry. As with every Fabric Exit
  edit, the switch changes only after Generate/Diff/Deploy.

If these keys or structures differ in your Ansible repo, the corresponding UI features will not work correctly.

## [16] license

This project is licensed under the **MIT License** - see the [LICENSE](LICENSE) file for details.

### What this means:
- ✅ **Free to use** for any purpose (personal, commercial, enterprise)
- ✅ **Modify and distribute** as you wish
- ✅ **No warranty** - use at your own risk
- ✅ **Only requirement**: Keep the original license notice

### Contributing
Contributions are welcome! Please feel free to submit a Pull Request.

---

done.
