# Changelog

What each release of NFA changed, and what to look at before an update. The newest release stands on
top. How to update is described in [README.md](README.md#05-update).

## NFA 0.1.90 upgrade notes

One of these asks for a look **before** the update: **The telemetry stack** (a browser, a Grafana or an NFA on another
machine, more than 30 GB of metrics, and NFA in a container). After it look at **What is not there yet** (something that
has died can stand among it), **Hardware** (an empty bay for a power supply needs one click), **ZTP** (one click, for a
switch whose model the target release does not know), **Cabling workbooks** (upload those with patch panels again) and
**Provision → Scan** (it asks now). In the first scans after the update messages say `Recovered` of what these rules no longer count, such as
`CPU Temperature Recovered` at 88 °C, `LLDP Topology Recovered` or `MLAG Pairs Recovered`: nobody has repaired anything.

- **LLDP**: a right cable to another maker's device was a `Port Mismatch` or a `Wrong Device`. A switch with
  SONiC, Cisco ACI or Onyx and a router with Junos send a port in words of their own beside the description
  that somebody typed, and the description was taken for the port. The plan decides now which of them is
  meant, and the long and the short form of a name are one: `Ethernet1/49` and `Eth1/49`, `Gi1/0/1`. A Nexus
  that speaks CDP sends its serial number behind the name, `n9k-1(FDO21120ABC)`.
- **Messages**: with a shortest time of 30 minutes between two of them and a scan every 10, every second one went out
  after 40 minutes: the third scan had ended some seconds early. A tenth less than the setting, five minutes at most, is enough now.
- **A scan** reads the modules of a switch with one `sudo`. One for each port wrote some 200 lines into `auth.log` of a
  switch with 64 ports, and as many into `syslog`, every ten minutes: after three days the logins of people were gone. What a watch over the logins sees now
  is `sh /tmp/nfa-monitor.XXXXXXXX/optical.sh` with the rights of root, once in each scan.
- **Telemetry → Enable** leaves a switch alone that sends its telemetry to a collector of the site. VRF, encryption and
  interval are one for all destinations: its VRF `default` became `mgmt`, 5 seconds became 30, and TLS went. Where
  **Enable** was pressed for such a switch before, that is still so, and the switch sends to both: set the three again as the
  collector of the site needs them, and choose that switch neither in **Enable** nor in **Disable**, which change or end both.
- **A new installation with telemetry on a server without a way to `get.docker.com`** ended one step before its end, with
  cron already running. It says that Docker is missing now, and goes on. And Docker that the installer fetches keeps
  its images as Docker does by itself: with `vfs` they took 4.6 GB instead of 0.8. Where an earlier version has written
  `{"storage-driver": "vfs"}` and nothing else uses this Docker, and the server reaches the internet: run
  `sudo docker compose down --rmi all` in `~/nfa/telemetry` (without it the 4.6 GB stay on the disk; the metrics are kept),
  delete `/etc/docker/daemon.json`, restart Docker, and run `./install.sh --enable-telemetry` again.
- **Docker for the telemetry is not installed where it would do harm**: a new Docker takes `172.17.0.0/16` and the networks
  behind it, and switches or administrators with an address there were not reached any more; on a node of Kubernetes its
  packages replace the `containerd` of the node. The installer says so and goes on without. And where a port of the stack is
  taken, by the Prometheus of the site on 9090, it starts none of it; two of three containers had gone on running.
- **A stack of the site in a folder called `telemetry`**: Docker Compose knows a stack by the name of its folder. Each
  uninstallation of NFA, also where its telemetry was never used, and **Remove Stack** took such a one for that of NFA
  and deleted its Prometheus with the metrics. Nothing of it is touched now, and NFA says what to do about the name.
- **A server without `cron`**, as the minimized Ubuntu, had a complete installation in which nothing ever ran: it is installed
  now, and with the next update. In a home on NFS with `root_squash` the installation ended half-way: it ends before
  the first change. And the nightly commit sends no mail any more where the server has a mail program.
- **The uninstallation** names a DHCP server of NFA that goes on. It did not end, but for the message "incomplete", where
  Docker is installed for something else and switched off.
- **The uninstallation** takes `www-data` and the account of NFA out of the group `docker` again, in which NFA had put
  them for the telemetry: it is as good as root, for every website of that server. Of an earlier version it does not know
  who has put them there: it names the command for `www-data`, and the account of NFA stays in the group.
- **An update keeps `telemetry/docker-compose.yaml`** when it was changed. Whoever had closed the ports of Prometheus there, as
  the manual advises, had them open again after each update. The file of the new version stands beside it.
- **An Ansible project in git**: a `git pull` in a shell that was open since before the installation took the group of the
  project from its folders, and what came next belonged to the group of its maker.
- **Container**: the logs of its web server grew for as long as it lives. Over 20 MiB they are cut to their last 5 MiB each night.
- **Exports**: optical `health` can be `unused` now, and BGP `health` can be `WAITING`, where both said `down` or `CRITICAL`. The
  counts have `unused` and `waiting_neighbors`: without them the others no longer add up to the total, on the start page as well.
- The manual says [what NFA does on a switch](README.md#what-nfa-does-on-a-switch): how often it logs in, what it asks,
  what that costs in the log of the switch, which pages change something there, and what stays.
- **Logs**: an SN2410 or SN2700 was critical at each start, for its SATA ports without a disk, `SATA link down (SStatus 0 ...)`.
  The disk of a running switch that is gone is known by what the kernel writes of the disk itself.
- **Timeline**: a switch whose neighbor was shut for a day had 432 rows of the same error there, and they pushed the
  log lines of all the other switches out. Such a line has six rows in a day now, then at most one an hour
  that says `keeps coming`, and the line of a second power supply is another one than that of the first. And a line that
  was read under two sections of the log stood there twice.
- **Two sites with the same host names** in one NFA: with `leaf01.ams` and `leaf01.fra` in the list of devices
  and switches that call themselves `leaf01`, every cable was wrong and an unplanned one stood nowhere. A name
  without a domain is the switch of the same site. So is one with the DNS domain behind it,
  `leaf01.ams.example.com`.
- **LLDP** names a server whose `eth0` is plugged in where its `eth1` belongs. The row said that no LLDP was received.
- **Ask-AI was told wrong things, and not told what the pages have.** What goes to the model was compared with the
  pages, question by question:
  - Every switch had "LLDP neighbors: 0". One that lost only its management cable was "unreachable, 0 neighbors" beside
    the rule "no LLDP means no power". It is told its cables now, and who still hears a switch that does not answer.
  - A question or a check for `border-2`, which this NFA does not have, was answered with the data of `border-1`. A name
    has to be the one of the switch, in any spelling (`spine2`, `Spine 02`, `leaf-01 to 04`, the name in the plan) or with a slip
    that fits one switch alone; of any other it is said that there is none. A check on "all leaves" asked the first 60 by
    name, and the other 140 were not mentioned.
  - ECN marks without a loss were "links degraded on both ends" at the top of the hourly analysis, a module whose server
    is off and a session that somebody shut down were critical incidents, and in a hall that is being built 285 empty
    ports hid the three wrong cables and the one uplink that was lost. What was lost comes first now, with since when, and
    apart from what no scan has ever seen up.
  - "What happened last night?" got the last hour. Night, morning, weekend, days of the week, dates, "at 3 am" and "two days"
    are understood, also in Turkish and German. After a morning with four faults the timeline of 24 hours was its last six minutes: the
    newest 13 of 530 events had room. It has the worst of every part of the day now, what forty switches saw of one
    spine as one event, and the events of cables, MLAG, EVPN Multihoming, Fabric Check, duplicates, routes and
    configurations as well.
  - It knows where an address, a MAC or a server is, which switches have a VLAN, the models, releases and serial
    numbers, the ports with pause frames and discards, and which traffic class these are of. Of hardware and optics it got the first switches by name, cut in the
    middle of a line: it gets the worst first now, and how many had no room.
  - The hourly report called the link flaps `UNKNOWN` on a day on which a single port had flapped, and the count of
    acknowledged findings "unknown" on every site.
  - What is over, a session that came back at once for instance, was a critical finding of the hourly report for three hours
    by its log lines, and ports without traffic made the bit errors `UNKNOWN`.
  - Rules that were not true: a raw BER of 1e-8 as a reason to reseat a module, an MLAG backup address that has to be the one
    of the management, "0 prefixes" in one address family as a fault.
- **Ask-AI** was told that switches of one role have the same AS number, VLANs and number of BGP peers, and that a
  difference is a misconfiguration. In NVIDIA's own designs each leaf has an AS number of its own. Its audit of the
  hardware found a `WARNING` on every healthy switch, in the kernel's lines of a start months ago; the audits read the
  last day now, and a port without a cable or a session that is shut on purpose is no finding.
- **Device Details** of a switch with Cumulus Linux 5.0 to 5.3: the lists of ports, bonds, VRFs and capture interfaces
  were empty, or had `+` for the only VRF.
- **LLDP** says `The switch has no such port` of a port of the plan that the switch does not list, `swp49s0` beside
  an unsplit `swp49`. It said that the switch or its lldpd did not answer, "or no such port".
- **Results** called a cable a red `Mismatch` with the P2P design beside a server without `lldpd`, a network card
  that sends no name, ESXi, or a switch that did not answer. It says `Not Verified` and why.
- **Matrix**: servers with the rack in their name (`r01-srv05`, `compute-r03-n07`) were leaves, in "Leaf pairs".
  The columns of a GPU fabric with several units, where each has a leaf for rail 1, are called `R1 su1` and `R1 su2`
  and no longer `R1` twice. And a switch that NFA reads is no `GPU` and no `Storage` for its name, `gpu-leaf-01`.
- **Cabling workbooks** with patch panels: the port of the panel was taken for the one of the far switch, and every
  cable was a mismatch. The ports of panels, cassettes and trays are passed over now. Of a server with both of its
  cables in one row only the first was read, without a word, or one cable was made from `Switch A` to `Switch B`:
  the card of the upload names the columns that are not read. A second table below the first one was lost when its
  columns stand elsewhere, and a table of ports there that is no cabling, with their VLANs or their addresses, made
  cables that nobody has. Upload such a workbook again, with one cable in each row: a table `Server`, `Switch A`, `Port A`,
  `Switch B`, `Port B` is not read at all any more.
- **VLAN Report** with an Ansible inventory in YAML, whose groups NFA does not read: every VLAN of a group had
  "0 devices" and counted as unused, and Delete said that no device has it while it took it from the group. The
  report and the dialog name the file of the group now. A VLAN with an IPv6 gateway only was "L2 Only", the IPv6
  address of a dual-stack VLAN was not shown, and a range as the key of a profile (`601-610`) was `NaN`.
- **VRF Report** shows every L3VNI that a VRF has, with the number of devices. It showed one, whichever file the
  directory lists first: one leaf with another number, cut off from the VRF of the others, was not to be seen. It
  counts devices with a folder in `host_vars` and names the VRFs that only a group has.
- **Generate topology.dot**: port 49 of a switch, written `49/1`, is `swp49` where the last LLDP run lists that port
  unsplit, and no longer `swp49s0`. `1/49`, `1/0/24` and `1/1/48` are unit, slot and port of another make: they
  stay as they are, and LLDP compares them with `Ethernet1/49` and `Gi1/0/24`. One port `1/0/24` of a stack
  of Catalyst switches had stopped the whole plan.
- **Overall Health** counts a switch that does not answer as not healthy in each report that could not read it:
  with 3 of 10 switches silent it is 73%. The others alone had made it 96%.
- **The telemetry stack** answers on the server itself alone: Prometheus (9090), Alertmanager (9093) and the ports 4318
  and 8889 were open on every address, without a login and past `ufw`, and who reached 9090 could read and delete every
  metric. 4317 stays open for the switches, and the pages of NFA see no difference where `PROMETHEUS_URL` in `/etc/nfa.conf`
  is `http://localhost:9090`, as NFA writes it. **Who reads Prometheus from another machine**, in a browser, with Grafana or
  with an NFA there, needs a tunnel or a second line for the port, see [README.md](README.md#ports-reference). And Prometheus
  keeps 30 days or 30 GB, what is reached first; the size had no limit, and what is above it is deleted when the update starts
  the stack. A `docker-compose.yaml` that you have changed stays as it is, in both: change it before the update to keep more.
  **Beside an NFA in a container** nothing of this happens by itself: its ports stay open until you take over the lines
  `ports` and `retention.size`, see [DOCKER.md](DOCKER.md#streaming-telemetry).
- **MLAG**: a bond that is down on both switches of a pair, or on the only one that answers, prepared for a server that is not
  there yet, is no warning any more: it stands in the row of the pair as `DOWN ON BOTH`. Down on one of the two stays a warning, and so does one
  that was up since the switches started or in the last week, and one whose cables have a link: its server is gone, or
  speaks no LACP.
- **Limits that healthy hardware passes** are higher now, or a warning in the place of critical:
  - the CPU is a warning from 90 °C and critical from 95 °C (75 and 85). A switch steers its fans to hold it between 70
    and 100 °C. Memory is a warning from 90 % and critical from 95 % (80 and 90), as the switch's own watchdog has it. A
    limit that you have chosen in Setup or in `notifications.yaml` stays yours.
  - a fan outside its limits is a warning. One that stands still, is bad or missing, or hardly turns stays critical.
  - an optical port with a module and no link is **Not in Use** where somebody has shut it or nothing was ever
    connected to it, and no longer `Down`, a warning for good. Once it has had a link it is `Down` as before, and so is
    one that gets enough light for a link: the other end is there, and FEC or speed do not agree.
  - a module that was unplugged is told for a week, and not once it is in another port. One that was pulled long ago stands
    there for one more week after this update.
  - the log line of a bond that loses a link (`link status definitely down`) is a warning on the page, and no message goes out
    for it: every server that restarts writes it. The line of the last link (`running without any active interface`) is one, too.
    Where the bonds of three servers or more go within ten minutes, as with a rack without power, they stay critical,
    and so do the peerlink of an MLAG pair and a bond to other switches that loses its last link.
- **What is not there yet** is no outage any more, and neither is a session or a module that somebody has shut. A fabric that
  is built piece by piece has the plan and the configuration before the cables, and its start page was red for weeks.
  **After this update** look once at what had died before NFA kept a memory of it, and whose switch has started again since:
  it looks like something that is still to come. It stands under **Never Connected** on the start page (with the pointer on the
  card the names of the ports), under **Not in Use** on Optical, as `NOT UP YET` on
  BGP (sort by **Health**, they come last), and on the MLAG page as `DOWN ON BOTH` in the row of a pair whose number of dual bonds is
  not full, or as a pair that `has never seen its peer`. And a server that was silent over LLDP before the update counts as one
  that never spoke: look at **No Information** in LLDP Results. The CSV files of these pages from before the update say what was red.
  - **BGP**: a session that never came up, at a port that has had no link so far, is `NOT UP YET`, which is no problem. A
    session that is shut on one switch is a warning at both ends, and the other end says where; for a switch that has no session
    with another switch left it stays critical, unless the ones that have shut it go on with the others: it was taken out
    itself then. A neighbor that is no switch of the inventory is critical for a day, then a warning: a server that is switched
    off, and a firewall or the router of a provider as well. One that tells no name over BGP, as most routers, stays critical.
  - **LLDP**: the ports of the plan that had no link so far are counted apart on the start page (**Never Connected**) and in the
    messages. Results, the matrix and Cable Check show them as missing, as before. A server of the plan that does not speak LLDP
    is no issue there either, unless it has spoken in the last week. A new cable that gets light, or is a copper cable plugged at both
    ends, and has no link is a failed one and no cable that is still to come.
  - a port that is shut in the configuration of its switch says so, `administratively down on the switch`, on the pages of
    the cabling, the maps, the Timeline and, as `(administratively down)`, in the messages. It read `Local Port is DOWN`, and a new
    cable does not help there. A cable of the plan that had a link stays a failed one, and critical, also when its port is shut.
  - **MLAG**: a pair whose second switch was never seen is a warning, `border-01 has never seen its peer`. When their
    peerlink has a link the two are there and do not find each other: that stays critical.
- **Fabric Check** finds five more things that a switch does otherwise than it is configured, each after two scans: an
  interface that somebody has shut by hand, with `ip link set` and not in the configuration (critical), a virtual gateway with another MAC address (critical), another
  MLAG priority than the one of the configuration, a VXLAN interface whose ARP suppression was switched off, and a switch
  that calls itself by another name than its configuration, under which its log lines arrive.
- **Hardware** judges `/run` like the disks: it is memory, and no service starts when it is full. And a clock that no time
  service sets says how far it is off, `3 minutes ahead`.
- **Provision → Scan** asks before it changes a switch. It wrote Base Config to every switch of Inventory that NFA reaches and
  had not set up, switched ZTP off there and gave it the name of Inventory, without a word: in a fabric that has
  been running for years, that was all of it: what it replaced lies beside it as `FILE.before-nfa`. It looks first now, names the switches and what it would do on each, and offers
  **Scan and apply** or **Scan only**.
- **Hardware** knows a bay that never had a power supply from one whose supply is gone. A switch that runs with one supply on
  purpose was critical for good, `PSU2/FAN: absent`: it is a warning of the page now, and no message goes out. NFA
  remembers which bays had a supply, and one that is pulled or dies is critical at once, as before. **After this update** the
  bays that are empty already stay critical until an admin opens the row of the switch and presses **Empty on purpose**.
- **Ask-AI** with one switch of forty that had been off for weeks: every answer had the confidence `low`, the hourly analysis
  compared itself with the state of before that, and no finding was ever resolved. A scan is complete now when nothing is
  missing but what silent switches have. Their names stand in the line of the confidence, and their findings stay open.
- **Assets** marks a switch whose `cumulus` still has the password that it was shipped with, and one where only NVUE still has
  it, so that the next `nv config apply` would bring it back: NFA up to 0.1.88 left switches with Cumulus Linux 5.9 and later so
  after ZTP. Only an admin sees `factory password` there. **On a switch that is configured by files**,
  `/etc/network/interfaces` and FRR, neither `nv config apply` nor `passwd` alone: both make NVUE write over them. What to do
  there stands in [README.md](README.md#assets). The switch reads its `/etc/shadow` for this in each scan; no password and no
  hash leaves it, and no message goes out.
- **Provision → Upgrade** does not take both switches of an MLAG pair at once, nor two leaves that have an Ethernet Segment in
  common (EVPN multihoming). With two or more at a time, and with the second right behind the first, the servers of the pair had
  no network for some minutes. Precheck names the pairs, and says where `clagd` or FRR gives no answer: take such a switch and its
  peer one after the other. Of an MLAG pair the secondary switch goes first. The second waits until it sees the first again and no
  server hangs on it alone. Not tried with an upgrade of real switches.
- **Provision → DHCP Server** shows how many addresses of a pool are free, `12 of 40 addresses free`. With more new switches than
  addresses the last ones got none, and only the log of the DHCP server said so.
- **ZTP** takes no switch down to a release that does not know its model. The target release is one for all: an SN5610 that
  came with 5.14 into a fabric of 5.9 was taken down to 5.9 and would have started without its ports. It keeps its release now
  and says why. The same goes for a model that NVIDIA's list of minimum releases does not have, such as the SN5640.
  Such a switch needs a configuration that its release takes, see [README.md](README.md#ztp-tab).
  Not tried on a real switch. **A script of NFA that you have saved needs it**: open **Provision → ZTP** and read what stands below
  the target release. Press **Apply to Script** and **Save** where it says so; where somebody has changed the script there, NFA
  cannot add it, and the text says what to do. Leave a script of your own alone: **Apply to Script** would replace it.

## NFA 0.1.89 upgrade notes

Five of these ask for a look after the update, and none before it: **ZTP** (two clicks, and the password of
the switches that an earlier version has set up or upgraded), **Provision → DHCP** (the pool that an earlier
installation wrote), **Provision → Upgrade** (it refuses switches that are configured by Linux files, and a step down to
an older release), **Fabric Check** (its first summary can name many switches at once) and, where NFA is
not alone on its server, **What belongs to the server** (a DHCP server that nobody wanted, files of another
website that were opened).

- **Fabric Check** names a switch that does otherwise than its own configuration says, `NOT AS CONFIGURED`.
  Somebody typed a command on it, or a change was applied by half: the configuration looked right, every
  port and session was well, and no page said why. There are eight kinds, and two scans in a row have to
  see each: an address that is missing on its interface, a route or a firewall rule typed by hand, a
  kernel setting (a switch that routes nothing any more), a line of FRR that differs from its file, a
  host at a port of the switch that it routes to another one, a file that was changed after NVUE wrote it, and a
  configuration that was applied and not saved. What drops packets is critical. They stand in the
  messages with the rule, the route or the line itself, on the Timeline, among the Open Issues, in Device
  Details and in what Ask-AI knows. The first summary after this update can name many switches at once: those
  where something was applied and not saved. **Enable Telemetry**, **Disable Telemetry** and **Set hostname** of
  NFA do that too, on a switch that does not save by itself (`auto-save`): its next start takes the setting away.
  `nv config save` on the switch keeps it, and ends the finding. Each switch makes the comparison itself at every
  scan, as root (`python3` through `sudo`), which its log shows; it reads only. See
  [README.md](README.md#a-switch-that-is-not-as-configured) for what is compared, and how to
  leave out a file that is changed by hand on purpose.
- **Provision → ZTP: the password of a new switch did not last**, with Cumulus Linux 5.9 and later. The script sets it
  as a hash, NVUE was not told, and the next `nv config apply`, such as the one of **Set hostname**, or the next restart
  put the password of the factory back. The script tells NVUE now. What to do:
  - Open the **ZTP** tab, press **Apply to Script** and **Save**; a saved script stays as it is until then. An orange line
    that stays under the password says what to do with a script that somebody has edited.
  - Ask the switches that were set up or upgraded before. That your password works today says nothing. Where
    `send-cmd -c "sudo grep -c isY/MpDAcSdgMppnXeMtf0 /etc/nvue.d/startup.yaml"` prints 1, NVUE has the password of the
    factory. Tell it yours on that switch: `nv set system aaa user cumulus password` asks for it, then `nv config apply`
    and `nv config save`.
  - **Leave a switch alone that is configured by Linux files** (`/etc/network/interfaces`, FRR). It prints 1 as well, and
    an apply would write over them. So would `passwd`, which tells NVUE and applies by itself.
- **Provision → ZTP**: behind a firewall that drops ping the script installed no other release. It asks for no ping any more.
- **Provision: a configuration that says only a part of the account `cumulus`** took the login away, without a word.
  With no account under `system aaa user` NVUE deletes `cumulus`; with keys of its own but not that of NFA, NFA is
  out; without a password the account was open on 5.9 and locked on later releases. `nv config show` prints every
  password as `*`, which locks it as well, and a saved `startup.yaml` often has the password of the factory. The ZTP
  script fills in what is missing now, **Upload** and **Sync** name such files, and **Re-deploy** changes nothing where
  a running switch would lose its login. What NVUE refuses is not left staged on the switch any more. What an earlier
  **Re-deploy** left there is the whole file, and the next `sudo nv config apply` would try it again: a **Scan** that has a
  hostname to set says `Somebody has staged changes on this switch` then. Look at `sudo nv config diff` there, and drop it
  with `sudo nv config detach`.
- **Provision → DHCP**: the first pool of a new installation has the mask and the router of its server. It was a /24
  with .1 as the router on every network: a server with a /26 offered addresses of other networks once somebody
  pressed **Start**, and scanned them. Gateway, DNS server and domain may stay empty now and are not sent then; the
  gateway and `example.com` had gone out instead; a pool in another network than NFA needs one. An update changes no
  existing pool: compare its mask, its range and its gateway with those of the server, and clear a DNS server and a
  domain that are not yours.
- **Provision → Inventory**: **Bulk Import** takes MAC addresses as `48B02D000001`, `48-B0-2D-00-00-01` and
  `48b0.2d00.0001`, and a list without roles takes the roles that `devices.yaml` has from the address plan; every
  switch had been refused. **Discover → Export to devices.yaml** on a fabric that NFA does not know yet gives the lines
  for Bulk Import.
- **Provision → Discover**: a **Scan** gave a switch the hostname of Inventory with `nv config apply` also where the
  names differ in capitals alone. On a switch that is configured by files that overwrites its interfaces and FRR, and
  elsewhere it applies what somebody else has staged. Neither happens any more, and a name with a domain is set
  without it. The actions of a Scan are for every switch of Inventory, not only for new ones, and the page says so.
- **Provision → Discover**: a new switch whose ZTP script has failed says `ZTP failed` and is left to ZTP. A **Scan** between
  two of its tries switched ZTP off there, the row said `Just Now`, and the switch stayed without its configuration.
- **Provision → Upgrade** refuses a switch that is configured by Linux files and not by NVUE. Precheck said `OK`, for
  every switch from Cumulus Linux 5.9 on has a `startup.yaml`, and the installer takes only that along: **the switch
  came back without its interfaces and its routing**, with `eth0` by DHCP.
- **Provision → Upgrade** refuses a step down to an older release. NVUE there refuses the saved configuration as a whole for
  one name that it does not know, and from 5.10 to 5.9 or from 5.15 to 5.14 the configuration that a switch is shipped with
  has one already: the switch came back without a configuration, and the page said `Upgraded`.
- **Telemetry → Enable** and **Disable** leave a switch alone that is configured by Linux files. The apply would have
  replaced its interfaces and FRR with the few things that NVUE knows. A file of NVUE that somebody has changed by hand
  since counts as well, also `authorized_keys`: where NVUE has keys for the account, the next apply, whoever starts it,
  takes one away that `ssh-copy-id` put there, as that of NFA. [Give NVUE that key](README.md#enable-on-switches).
- **Provision → Upgrade** tells NVUE the password of Quick Settings where the configuration that it restores still has
  that of the factory, which the next `nv config apply` brought back.
- **A scan asks sudo for no password.** Where the key of NFA works and sudo wants a password, as after
  `send-key.sh --no-sudo` or an installation that brought the key back alone, each scan was fifty failed logins, and from
  Cumulus Linux 5.15 on the fifth one locks the account of the switch for everybody, for 15 seconds or as long as the site says.
  The **Scan** of Provision → Discover, which also runs every five minutes by itself, asked twice each time, and asks for
  none either.
- **Setup → SSH** and `send-key.sh` try a password on one switch at a time until one takes it, and after two refusals
  on no other one. Twenty or fifty at once locked the account everywhere where RADIUS, TACACS+ or LDAP checks it.
- **Provision → Base Config** keeps what it replaces at the first time, as `FILE.before-nfa` beside it. An automatic
  logout in `/etc/bash.bashrc`, a banner or a `.profile` of the site was gone, also after a **Scan** that deploys it by itself.
  What an earlier version has replaced is kept nowhere: put an automatic logout that your site asks for back there.
- **Device Details**: a live capture, a log or a PCAP that starts clears only files of NFA in `/tmp` of the switch. It
  deleted every `capture_*.pcap`, `live_*.txt` and `tail_*.txt` there that was an hour old, whoever had made it.
- A scan started a program for the name of every interface, three times: with 2,000 VXLAN or VLAN interfaces a switch
  was busy with that for ten seconds and more.
- **Tracepath** knows the networks in which the switch of a host is not the one that routes for it, and says
  where a way is broken. With the gateways on the borders or on a distribution pair, every question failed
  ("No usable route", "not found in any device"), or the path was "border-01, local switching" for two
  hosts in two racks. Now a host is where its MAC address is on a port, hosts of one VLAN are switched,
  and others go over the **Gateway**. The same for two sites, leaves with nothing but a default route, a
  service address that servers announce, downstream VNIs, and spines that NFA does not read. A route
  of its own, such as a static one to a VPN appliance in a VLAN, wins over what the other leaves have as
  their default route: the path led over the borders. And faults looked like a whole path: a VLAN that
  is not joined between two racks, a host that is off, a network that a second leaf has as well, a firewall
  that does not answer at one of two borders, a tenant that no firewall leads into, an address that two
  machines have. Each path is now checked against the tables of every switch on it. A switch that did not
  answer the last scan counts as long as the others lead to it; a server at it alone was drawn at the other
  one of the pair. **Ask-AI** gets the whole way from a switch as well, in a routed fabric it was given the
  first switch and took it for the end, and the reasons why a way ends.
- **MLAG** names the switch that the other one has lost, in the message too, and says when `clagd` does not
  answer there. "Peer Device" was a dash, and the reason stood on the Hardware page.
- **Search** finds what it has under other spellings: a MAC address as Huawei, H3C and HPE write it
  (`4438-390a-8e54`), an IPv6 address written in full, and a server by its name with the domain when LLDP sends
  the short one. The routes of one switch read a next hop that is some routers away (iBGP, a static
  route to a loopback), which was "No Route", and the hosts of redistribute neighbor (`T[10]`). With one
  VXLAN device for each VNI, or with EVPN Multihoming, every switch seemed to have a MAC address itself.
- **Hardware** names more of what makes a switch useless while its ports and sessions look well, as a
  warning, on the Timeline and in the messages too: a DHCP relay (`dhcrelay@RED`), `rsyslog` or
  `neighmgrd` that does not run, and an `nvued` or `lldpd` that runs and does not answer. Critical are
  a disk that became read-only and one that has no room for more files, though `df` says that it has.
- **Hardware**: `fan_rpm_critical` and `fan_rpm_warning` of the notifications count again where NVUE gives no answer, as on a
  switch without `nvued`, when somebody has changed them. The shipped 3,000 and 4,000 RPM say nothing there.
- **Messages**: four faults were red or orange on a page and no message told them, or only the immediate mode.
  The summary names each once two scans in a row have seen it: a MAC address at a server port of two
  switches (a server that is moved is at both for a moment), a port that its switch has shut and that
  is in no design, ports that discard packets of the lossless class, and a BGP update storm with its
  switches. Of a storm the line also says the route that comes and goes and the switch that sends it
  (`172.31.79.0/31 from leaf-06`): the scan reads the table of one of the switches four times within
  ten seconds, never one with more than 50,000 paths. Many routes that change once each, as on a morning when everybody starts to work, are
  no storm there, and have no line on the **Timeline**, which had one for each session of each switch. The
  storm stands among the Open Issues as well, and the MAC address on the maps and in
  Device Details. On the Timeline there is now when that address began and ended, and the same for an IP
  address that two machines answer for, a possible loop and a critical EVPN Multihoming segment.
  With so many kinds the summary has up to 25 open issues: in a bad night 15 lines had room for the critical ones alone.
  And **Fabric Check** has two messages in the `immediate` mode, one for the links and one for what a switch does otherwise
  than its configuration: that can stand for weeks, and the end of a link's fault is told beside it.
- **Duplicates** finds a host whose address stands on the VLAN interface of a switch as well, by one wrong
  digit for instance. Who was behind that switch reached the switch and not the host, and the page
  stayed empty: it compared the addresses of hosts with each other. It is an active IP duplicate with the
  switch, its interface and the port of the host, once two scans in a row have seen it.
- **Link Error** finds a cable that damages frames before the job starts. On an idle link 2,000 frames
  pass in ten minutes: a cable that spoils 1 in 1,000 gave two errors a scan, never the ten that a grade
  needs, and read "Good". Now the scans of an hour count together when each of them is over the critical
  share of 1 in 10,000.
- **Hardware** also reads what a switch says of its own health (`nv show system health`, Cumulus Linux 5.10
  and later) and gives the reasons that no other row has, as a warning once two scans in a row see them:
  a service that turns the fans up, reads the sensors or watches the memory, and the ASIC.
- **Fabric Check** names a switch in maintenance mode, and since when (`nv set maintenance unit`, Cumulus
  Linux 5.13 and later): the others route around it while its sessions stay up, so that no page said why
  a spine carried nothing. It is a warning when two scans in a row see it, and stands in the summary,
  on the Timeline, among the Open Issues and in Device Details.
- **Fabric Check** compares the collected configurations with each other. A gateway of a VNI typed wrong on
  one leaf is a fault that travels with the server: behind that leaf it reaches nobody, and every page
  was green. Critical are a gateway address or its MAC, a subnet, a VRF or an L3VNI that a leaf has
  otherwise than the others behind the same spines, and a router ID, a VTEP address or a link net that is used twice. The page
  has it after the next collection, a message follows when the one after it has it too.
- **BGP**: a session that is up while its BFD is down is a warning, when two scans in a row see it, with
  the neighbor in the message and both ends of the time on the Timeline. Something on the way drops the
  packets of BFD; each page called such a session healthy, and a neighbor that died was noticed after
  the hold time and not at once.
- **BGP**: a session that is busy by nature is no update storm. One with the table of an Internet
  provider has a hundred updates a minute, now half and now twice as many, and was held against the
  lowest rate it ever had: critical in nearly every scan. A storm is three times the usual rate of
  the session as well, which the analysis learns over a day and a half. Until then, on the first day after this
  update above all, it can still name one.
- **PFC/ECN**: packets that a switch drops in a class that is not lossless are no finding any more. Without
  RoCE, and in its lossy modes, a full buffer drops packets as it is meant to; the page, the start page
  and the prediction were red by them. The collected configuration says which it is, and pause frames of that
  class at a port of the switch say that it is meant to be lossless, by a file of the switch or for the others of the fabric.
- **LLDP**: a right cable was a wrong one, with a message, when its far end says nothing that can be
  compared. Network cards of Broadcom, Intel and NVIDIA speak LLDP by themselves, without the name of
  their server or with that of the card (`Broadcom Adv. Dual 25Gb Ethernet`). Beside the server they
  are left out now; alone they are `NO INFO`, `The neighbor sends no name`. That says nothing of the cable: a wrong one
  behind such a card is no failed one any more either, until `lldpd` runs on the server. Where card and server speak
  by turns from one address, the card keeps the name of its server. The same goes for the right device
  whose port has no interface name, such as ESXi or a router that sends a description, and the port of
  an Onyx switch is read.
- **BGP**: a session whose peer does not speak one of its address families, as IPv6 with a firewall
  that has none, is up. Cumulus Linux prints `NoNeg` for it: the coverage of that switch was partial
  for good, and `BGP Neighbors Down` never had its end there. Sessions of the Unreachability and
  Flowspec families may be without routes: they have some only while something is wrong.
- **MLAG**: of the bonds only one that `clagd` holds down makes a pair `Broken`. A conflict that it names, such as an
  MLAG id on one switch alone, and the minutes after the start of `clagd` are a warning. So is what it
  finds different between the two switches as a whole, `Peerlink MTU mismatch between clag peers` for
  instance: it stood in its answer, and the pair was healthy.
- **Alarms that a healthy network had for good**, for it was built in another way than the one they were
  written on, do not come any more. Three that stand while you update can stay, for NFA cannot tell them from a fault
  that is there: a VRF `without its BGP routes` for a week at most, an `isolated` VNI until another switch of its site
  has it again, and a critical segment of EVPN Multihoming until both switches have the VLAN:
  - **Routes**: a VRF of a tenant that lost routes to single hosts alone has lost none. When the last server
    behind another leaf was switched off, each leaf of the VRF was `without its BGP routes` for a week,
    and where a third of the servers is shut down each evening the route tables `shrank` each evening.
    A leaf that lost the hosts that others still reach is critical as before, one scan later. A VRF
    that was deleted on purpose has not `disappeared`.
  - **Duplicates**: a leaf with more than 800 VNIs, or with as many addresses that have moved ten times
    in their life, was `partial collection coverage` for good; a duplicate that is quiet for a week
    was hidden on the page and counted in each summary.
  - **EVPN**: a VNI that two sites use, and that the other site never was to reach, was `isolated` when
    the second leaf of its own site gave it up. A VLAN that one leaf of a multihoming pair has and the
    other not yet is a warning that says so, `leaf-06 lacks 10030`, and critical after a day; each of
    their segments was critical at once.
  - **Fabric Check**: a planned change of the MTU was `another MTU than configured` until the next
    collection, for up to twelve hours. A server and its BMC at one port made the check `partial`.
  - **BGP and Duplicates**: a switch for layer 2 on which FRR is switched off was `partial` as well.
- **Messages** name the server behind a session that flaps, `default/swp5 (gpu-07): 3`, and the session
  that somebody has shut. A planned port that hears two neighbors has `two neighbors`, not a wrong one.
- **What belongs to the server and not to NFA** stays as it is now, in an installation, an update and an uninstallation:
  - **DHCP**: the package of the DHCP server starts its service at once, with any `dhcpd.conf` that lies there. A server
    that had one from before gave out the old addresses after the installation, and an update did so where somebody had
    removed the package on purpose: it came back with the pool of NFA. The service stays off until **Provision → Start**.
    An update names a server that an earlier version may have started; if nobody wants it,
    `sudo systemctl disable --now isc-dhcp-server`.
  - **An Ansible project that a team shares by its group**: every update, and every commit on the page, gave the folder
    `.git` to the web server, and the next commit of a colleague ended with `Permission denied`. Owner and group stay now,
    the pages have their right by ACL, and this update gives back what was changed; not one with `--admin-update`, and the
    container still gives a project to its own accounts.
  - **Another website in the same web folder**: every update gave its files to the account of NFA and opened them, a
    `.htpasswd` as well, and the uninstallation deleted each `.iso`, `.img` and `.bin` there. Look at the owner and the
    mode of such files once after this update: what was opened stays open.
  - **Packages**: an installation brought `python3-pip`, which NFA does not use, and with it a compiler and a new `libc`, for
    which Ubuntu restarts the services of the server: some 120 packages instead of 17. It asks whether NFA may be installed before
    it installs the first one, and names the sites of an Apache that goes off; the uninstallation says how Apache comes back.
  - **Programs of the site** in `/usr/local/bin` with the name of one of NFA (`get-conf`, `send-cmd`, `pping`, `zzh`) were
    overwritten, and deleted at the end. They are kept as `NAME.before-nfa` and come back.
  - **A server with the umask 027 or 077**: the log of the DHCP server stayed empty, `tmux` had an error for every other
    account, and each update said that the site of nginx had been changed.
- **Setup → Users** is a place of its own for the accounts of NFA, below the steps: who can sign in, a new user,
  one less, another password. The menu under your name offers the same as before. The line about the passwords
  that NFA was shipped with leads there.
- **Device Configs** says that no configuration has been collected yet, where it asked to select a
  device above an empty list.
- **`send-cmd`** takes `last reboot`, `which reboot`, `systemctl status ztp` and `nv show system reboot`.
  It refused them for the word, though they only read.

## NFA 0.1.88 upgrade notes

Five of these ask for a look before or after the update: **ZTP** (one click when switches come with
Cumulus Linux 5.0 to 5.8), **The container** (no SSH service of its own any more), **Other accounts of
the server** (a backup script may need a group), **`send-cmd` and `pping`** (status 1 when a switch was
not reached) and **Overall Health** (the figure can fall).

- **ZTP** provisions a switch that comes with Cumulus Linux 5.0 to 5.8. The `awk` of these releases
  could not read a pattern of the script: it refused every `serial-mapping.txt`, and said "Serial
  mapping validation or download failed; refusing provisioning". An update keeps the script of your
  server: open the **ZTP** tab, press **Apply to Script** and **Save**. What you have added stays.
  Only when the page asks whether to replace a script of an older form, copy your lines first.
- **The start page**: the lines of **Open Issues** name the first five of what they count: BGP
  sessions, pairs of MLAG, failed cables, links whose ends differ, critical and weak ports,
  switches with a broken part and those that wrote the log lines. Most of them were a number.
  The list opens by keyboard too (Escape closes it), and so do the cards above the table of a
  report. **Overall Health** goes on measuring when a switch does not answer: BGP, Hardware, BER,
  Link Flap and EVPN Multihoming were left out of it then, and it read 99% with half of the
  hardware critical. In a large fabric some switch is always silent, so the figure can fall with
  this update. Three numbers say what they count, such as the routes of EVPN, the sum over the
  tables of all switches.
- **Messages**: a critical log line that is written again every few hours is told each time, by the
  summary as well; from the third on it was silent or late. In the `immediate` mode a weak optical
  module beside a link that comes and goes is told once, not each time that the link is back, and
  a second dark link of a switch, or one beside a critical module, when it has been dark for an
  hour. A module that is pulled beside a dark link is told at once. None of them was. The message
  names the dark, the pulled and the bad modules of the switch together.
- **Logs**: lines that a healthy switch writes are no fault any more. Each member of a bond writes
  `Enslaving as a backup interface with a down link` at a start, and when NVUE makes the bond: every
  leaf with bonds was critical then, with a message. `ntpd` says once a day that the leap second
  file of the image has expired, which was an error on every switch with NTP. The same goes for a
  look at port 22 by a monitoring system, `ptp4l` when a server restarts, SNMP on a switch without
  PoE, and what `smond` and `rsyslog` say before the other services are up.
- **Hardware**: the amber light of a switch names the power supply that is not there,
  `SYSTEM LED: amber (PSU2 absent)`. When NVUE gave no answer in one scan, the messages held the
  speeds of `sensors` against 3,000 and 4,000 RPM, where healthy fans turn slower on several models
  (SN2201, SN2700, SN3800, SN4600C, SN5600).
- **Optical**: a port with a QSFP28 or SFP module that was shut and opened again was critical in the
  next scan, `Laser bias ... module flag is On`, beside a healthy value. These modules keep a flag
  until somebody reads it. A low one is none any more beside a value within the limits of the module.
- **A scan** no longer waits for a program that hangs on one switch. An `lldpd` that gives no
  answer held it for three minutes each time, and on Cumulus Linux 5.0 to 5.8 a log or a module that
  cannot be read for up to 27: the `sudo` of these releases cannot be ended from outside.
- **Tracepath** finds the address that a switch has on a VLAN or a port, the gateway of a host for
  one. It had no answer for most of them, and named a switch beside the right one for the others.
  The way out of the fabric has all borders that the default route names, also one whose firewall
  LLDP does not show. A warning says when the port of an endpoint is shut or has lost its VLAN.
- **Topology maps**: when one leaf was not read, v2 showed each server behind it as critical, and
  the 3D map in red. The panel of v2 says now that one link was not read. The list of problems
  sends nobody to look for the power of a switch that its neighbors still see: what is broken
  there is the way to it. The 3D map offers no device page for a server, which was an empty one.
  Where one leaf has lost a VLAN on the bond of a server, both maps and **Device Details** say of the
  other one that it has no backup. They named the first as what backs it up.
  They draw every server that has a cable in the plan. One that `endpoint_hosts` did not name was on
  no map, and its switch was `ok` while the cable was gone. In a fabric with many servers in the
  plan the maps grow with this update. What a switch hears and the map does not draw, such as a
  switch that somebody has plugged in, is a list of its own under **Problems**: **Not on this map**.
- **LLDP Archive**: a comparison of two reports puts each changed row under its own switch. A row
  names none, and it could stand under the one before.
- **LLDP Results**: the CSV, also that of the Cabling Matrix and of the export, says when a switch
  has shut a port itself (`Local Port is DOWN, shut by the switch: BPDU guard`), and so does the
  matrix. The page and the maps did; whoever got the file changed the cable. A port of a switch
  that was not read, or whose `lldpd` gave no answer, says so in all of them, and no longer "No
  LLDP Response Received": the one change in the JSON, in its `connection_health`.
- **Download CSV** on the reports whose file begins with lines of notes, as Hardware, Link Flap
  and Logs: they name the Analysis Scope and the switches that were not read. "Rows exported:
  54 of 54" said nothing of the 55th.
- **What a message says**: of a port that its switch has shut, why (`shut by the switch: link flap
  protection`); of a service that came back by itself, that it `crashed` and that a cl-support is
  on the switch; of a BGP session that somebody has shut, on which switch. In the `immediate` mode
  the message about the two ends of a link begins with what there is, `1 speed mismatch (...)`. It
  began with `MTU mismatches: 0`, which is all that a telephone shows.
- **Config Drift and the Timeline** give a changed setting before and after, `mtu 9216 → 9000`, and
  not the line that went. An event of BGP names the neighbors that went down or came back.
- **The start page** has a card for ports without their VLAN and, where switches run MLAG, one for
  its pairs; only **Open Issues** told of both. **Total Interfaces** opens the report that has the
  number, not always Optical.
- **Validate** in Fabric Deploy finds two things that NVUE refuses at the apply: a VNI that a switch
  uses twice, and a member of a bond with a bridge or a VRF of its own.
- **Setup → Run NFA** says that it waits while another scan runs. It showed `(no output yet)` for up
  to five minutes.
- **`send-cmd` and `pping`** end with status 1 when a switch was not reached, so that a script that
  calls them hears of it. Check the scripts that use them.
- **Ask-AI**: more forms of a secret are masked in what goes to a cloud provider: the `passphrase`
  of `nv action`, the password that a program takes as an option (`curl -u`, `sshpass -p`,
  `ipmitool -P`) in a command that `sudo` wrote down, the SNMP communities and SNMPv3 keys in the
  JSON of NVUE, where they are names, a password with `@` or `/` in an address, and the name that
  somebody tried to log in with when no user has it: now and then that is the password.
- **Config Drift** says since when a configuration has not changed: `none since` its first
  collection. It said `never`, an hour after the installation as well.
- **The messages to Slack** that quote a line of the log show `[hidden]` in place of a password or
  another secret in it, as the exports do since 0.1.87. The page **Logs** has the line as it is.
- **Logs**: what the time service writes when it starts is no error any more. Six lines of it
  counted as errors of the switch, and were a message in the `immediate` mode, after each start.
  Nor is `pidof: can't read from 12345/stat`, a process that ended while somebody looked for it.
- **Device Configs**: the files in the ZIP have the time at which they were collected. All of them
  had that of the download, also the one of a switch that had not answered for weeks.
- **On a phone, a tablet and in half of a screen** every button can be reached. Beside their list
  Device Configs, Device Details, the Command Runner, the Console, Setup, Fabric Config, Fabric
  Deploy and Fabric Migration cut some of them off, `Deploy` for one, and did not scroll there. So
  did three tabs of Search. On a phone the list stands above the page now. **Setup** opens each
  step at its title: after a long one that somebody had scrolled it stood in its middle.
- **Provision**: an OS image can be uploaded where `/tmp` is small, as on Ubuntu 26.04, which gives
  it half of the memory: the upload put two copies there, and two on the disk. It takes three now,
  all on the disk. For an image of 2 GB or more the page says where to copy it by hand; it said
  `Unexpected token '<'` after the upload. Who leaves the page during an upload is asked first.
- **Assets → Edit Devices** and **Setup → Inventory** save `devices.yaml` again after a switch was
  added, renamed or removed on **Provision → Inventory**. From then on every save there ended with
  `Operation not permitted`, until the next update of NFA.
- **Inventory → Set as expected topology** says how many cables of the present `topology.dot` the new
  plan does not have, in the preview and in its question. The plan of one new rack took the place
  of the 439 cables of a fabric without a word of it.
- **Edit Devices** on Assets and **Edit Topology** on LLDP Results ask before they throw away what
  somebody has typed: a click beside the window or in the menu did it without a word.
- **Optical** names the module of a port in its details, with vendor, part and serial number: what
  to order when it has to be replaced. **Transceiver** has the type of each module and the length
  that a cable says of itself, and how many modules the filters leave. All its numbers were those
  of all modules. The exports have both at the end, `medium` and `length_m`.
- **Timeline**: a BGP update storm is a line when it begins, when it gets critical and when it is
  over. Each of its sessions wrote one with every scan, 1,152 a day for the eight neighbors of one
  switch, its end never, and the oldest events of all other sessions went for them. A port that
  lost its VLAN stands at the time of the first scan that missed it; it stood at that of the
  second, behind what had broken after it. The page says now that the order of two events of the
  same scan is not known. New on it is a link of the design that goes down and stays down for two
  scans, and its return: the one of a server left no trace. There is no second message for it.
- **Inventory → Rack / Unit Mapping** warns of two devices at the same place, as a line that was
  copied and not changed gives them.
- **Fabric Migration**: of two administrators who change the rack patterns at the same time, the
  second reads what the first has changed and saves again. The line of the first was gone.
- **VRF Report** names the list that decides what it counts as infrastructure, `infra_vrfs` in
  `group_vars/all/bgp_profiles.yaml`. Neither the page nor the manual did.
- **Assets** shows a switch that was added or moved to another address since the last scan as a row
  without information. The whole page was empty until the next one. Of a switch that does not
  answer it says when `its neighbors still see it`, and so do the messages: it runs, and what is
  broken is its management link or its login. That `sudo` asks for a password on a switch, which
  the notes of 0.1.84 promised, it says now; the page had dropped it.
- **The reports by keyboard**: the details of a row open with Enter too. Tab reaches the first row
  of a table, the arrow keys the others. They opened by a click only.
- **The Console, Commands, Device Details, Device Configs and Telemetry** list a switch that is in
  `devices.yaml` and not yet in the Ansible inventory. With a project they showed only those of it.
- **All pages** say why no answer came: the work took longer than the web server waits, NFA is being
  updated, a file is too large. They showed `Unexpected token '<', "<html>"... is not valid JSON`.
- **cl-support** and captures: a download from a switch goes on as long as something arrives. It
  ended after two minutes, so that a large bundle never came over a slow line.
- **The notes of the releases** stand in this file, `CHANGELOG.md`, and no longer in the README. The
  Guide shows them under **Changelog**.
- **Search** finds a server by its name and says to which switches and ports it is connected, one
  that is switched off from the design. The answer was "No results found". It finds a part of a MAC
  address as other vendors write it, `4d69`, `0a8e.54a6` or `44-38-39`.
- **The boxes that look for a switch** take a name with a blank at its end, as it comes out of a
  terminal. Eight of the reports said "No results found", and the lists of nine pages were empty.
- **VLAN Report** writes the VLANs of a profile as they are, `601-602, 604`. It wrote the first and
  the last one, `601-604`, and a profile with 100 and 4001 was `100-4001`.
- **Cabling Matrix**: with one switch that was not read, **Link quality** left every link of the
  fabric unrated. Now only its own.
- **Fabric Deploy** calls no change synchronized that was generated and never deployed. Once the
  page was loaded again it did, until the next Config Scan. It knows from the first Config Scan
  after the update on, also the nightly one, which generated file was compared.
- **The container** keeps the time of the last LLDP report when it starts. The **Wiring** pages
  showed that of the start until the next check.
- **Other accounts of the server** cannot read the configurations of the switches, the raw logs and
  the reports any more. `configs`, `hstr`, `monitor-results`, `generated_config_folder` and
  `downloads` below `/var/www/html` belong to NFA's account and the group `www-data`. A backup
  script that reads them with another account needs that group: `sudo usermod -aG www-data <account>`.
- **Setup** tells administrators which account still has the password NFA was shipped with, `admin` or
  `operator`, and leads to the dialog that changes it.
- **The container** starts no SSH service of its own any more (TCP/2033), and its `nfa` account gets
  no password. It had passwordless sudo and the password `nfa`, which everybody knows, and every other
  container of the host reached it. Use `docker exec` for a shell. Who needs the service creates
  the container with `-e NFA_SSHD=yes`; a container that has `NFA_SSHD=no` stays as it is.
- **The web server** gives out no file below a hidden name beside the pages, except
  `/.well-known/`. A scan puts its reports and the logs of the switches together in such a folder,
  under a name that nobody can guess, and no login was asked for it.

## NFA 0.1.87 upgrade notes

- **The exports of Config Drift and Logs** showed secrets, and by default they can be read without
  a login. That of Config Drift names the first changed line of a configuration: when it set an
  SNMP community, a password or another secret, the value stood in it, for up to 90 days. That of
  Logs has what a switch wrote down in the last three hours: commands, as `nv action upload ...
  scp://name:password@server/...`, and the names that somebody tried to log in with, which is the
  password now and then. They read `[hidden]` now, and a line of a snippet is not shown at all, in
  the changes that are older than this update as well. If the exports of your server are open and
  such a value was set, changed or typed while NFA was running, take a new one.
  [Close the exports](README.md#close-the-exports) if nobody reads them: a mask knows the usual forms of a
  secret, not all.
- **Ask-AI**: what goes to a cloud provider, and the report in `/ai/export_json`, no longer have the
  password in an address of `scp://`, `sftp://` or `ftp://`, nor the community in the lines
  `trap2sink`, `com2sec` and `trapsess` of a snippet for `snmpd`. Those with `https://` and
  `rocommunity` were masked.
- **Timeline**: a link whose ends differ in MTU, speed, FEC or autoneg, and a port without a
  VLAN of its configuration, are events when they begin and when they end. Routes that were lost
  and a VRF that disappeared have an end as well. It says when no scan has completed for a while,
  and since when NFA has recorded events: an empty chart read as a quiet time. A change of a
  configuration says between which two collections it was made, and three faults of the hardware
  on three switches are no longer one row.
- **Topology maps**: the panel of a switch asks Fabric Check, Duplicate and PFC/ECN as well; it
  said "ok" for a port without its VLAN. Without the endpoints, v2 counts the cables to them
  too. The row of a missing cable says what its port is cabled to. The CSV of the lists on v1
  works.
- **Column filters**: a value that comes with a refresh is shown when only a few were
  unticked. On an open Timeline without "Logs" it hid every new kind of event.
- **A switch that answers ping** is asked twice for Assets. One lost connection was a critical
  "Device Unreachable", and a switch less in every report of that scan.
- **Fewer messages**: a BGP session that flaps about three times an hour is told once, not each
  time that the last hour has a third one. In `immediate` mode so are an update storm, a port
  that flaps, one with bit errors, an optical module at its limit and log lines; a second port
  is told, that one gets worse, and another critical line, and the messages about bit errors and
  optics name the ports, those about logs the lines. The cables of a switch that one scan does
  not read are no warning any more; two in a row are. Those of a switch that is unreachable come
  with the message about it. The summary has one line for a switch that no report has, not one
  for each report. What is about the whole fabric has the device `Fabric`, no longer `_fabric`.
- **The default summary** names critical log lines, with their time, and the ports that flap,
  lose frames or have a bad optic, when that is critical, and a new one sends it again and
  stands first. Only none or some of them counted, and a second one waited for nine o'clock. The
  line that is there once stands before the ten that followed from it: "Out of memory: Killed
  process (switchd)" before its links. The links of all servers that reboot are one line with
  their number, and a switch that loses several servers at once, because a rack went dark, has a
  line of its own.
- **Fabric Config**: a device with a file of its own that has its VLANs from a group can get a
  DHCP relay, and the dialog offers the VRFs of its groups. A host that the inventory names in a
  range (`leaf[01:04]`) can get its VRFs. With a comment behind a header of the inventory
  (`[leafs] # hall 2`) NFA did not know the groups of any device, and one that is not UTF-8
  closed the page. A VRF deleted everywhere is no longer called "deleted" without a word when a
  file of a group still defines it.
- **Fabric Deploy**: the box of a group goes for its devices in all of their groups. One that
  stood in a second group as well was deployed although its group had been unticked. A Deploy
  says when somebody has generated again since your Diff, and **Config Scan** calls no device
  synchronized whose generated file is old: a line below the cards names the devices that are
  neither pending nor synchronized, and what to run.
- **Fabric Migration** gives no first profile to a port that has become a bond member or a
  routed port meanwhile, and does not offer one with sub-interfaces. Rollback says what it
  writes, a loaded plan which of its ports are on another profile by now, and the last line of
  a Deploy its devices. Generate and Diff may take longer than five minutes.
- **VLAN Report** and **VRF Report** say where the profiles are when the project keeps them in
  a file that NFA does not read, `vlan_profiles.yml` for one. They said that there are none.
- **Commands** and the Command Runner of Details: a `grep` that finds nothing is no failure any
  more; both wait while the switch answers another command, and show what came before a
  deadline. A byte that is no UTF-8 no longer costs the whole answer. `grep -c` is allowed.
- **Details**: its tabs wait for each other. Two of them, opened in a second, ended in
  "Another command is already running on this device". A live capture that could not begin
  no longer ends in "Capture complete", and leaving a running one asks first. A port that
  discards is named also when one of its two counters is unknown.
- **Logs**: a text search opens the lines that have the text, for the first ten switches, and
  the file has these alone. It chose the switches, and showed all of their lines.
  What a switch writes because a program reads its state through NVUE ("Unable to parse vtysh
  output", "Can't mount, would change RO state") is information, not a warning on each switch.
- **Tracepath** writes its warnings under the result, with the switches and the age they are
  about. They were in a tooltip, and a tablet has none. A leaf that has the host at a port of
  its own and still sends its traffic on to another leaf is named, and that one too; the page
  said only "The selected VTEP does not own the endpoint".
- **Ask-AI**: its audit of the optics says that the module list of a switch has no alarms in
  it. For a module without light it said "clean", with high confidence.
  Ask-AI and the hourly report are told of a BGP update storm, and by name of a port that its
  switch has shut, a loop and a VNI that reaches no other switch.
  Each tab of the browser keeps its own conversation. A suggested command leads to a page
  that takes it: Commands for one that reads, the Console for one that changes something.
- **Search**: the time above a table is that of its rows, and a line says that a newer scan is
  there. A tab that stayed open showed the new time above the old rows.
- **cl-support**: the old bundle stays on the switch until the new one is there, and the page
  says why none was made.
- **Files that Ansible does not read**: with a folder `host_vars/<device>/` or a second file
  beside its own, a device gets or loses no bond, port, relay, VLAN, VRF or leaked subnet any
  more in the file that Ansible ignores; the page names the one that it reads. It said "saved",
  and nothing came to the switch. A profile that a file with broken YAML names is not deleted.
- **Reading commands**: `journalctl -n` takes a number only. Options behind it could delete the
  logs of a switch; Commands and the Command Runner are open to administrators only.
- **Predictive**: a warning has 48 hours at least, as its card says.
- **A comment behind a value** of `/etc/nfa.conf` is no part of it any more. With
  `PUBLIC_EXPORTS=false # ticket 4711` the exports stood open, with `CABLE_CHECK=false # ...`
  Cable Check, and Setup showed both as on; optics were collected with
  `SKIP_OPTICAL=true # ...`. Of these two switches only `true`, `1`, `yes`, `y`, `on` and an
  empty value are on.
- **`send-cmd`** refuses `nv config apply; nv show system` and `/sbin/reboot` as it does
  `nv config apply` and `reboot`.
- **The start page** counts a port that its switch has shut and that is not in the plan as an
  open issue. It was on the Timeline only.
- **A new installation** says that there is no scan, or no device, yet, on most pages also
  where to add one. LLDP Results, the maps, Predictive and Assets had "HTTP 404" or the path of a
  missing file there, Fabric Config went on "Loading devices...".
- **The reports**: Link Flap shows the ports of a switch that did not answer as not read. They
  were OK, and counted as stable; the export still has them as `ok`, and their number as
  `unread_ports`. A card there, on EVPN-MH and on MLAG says how many there are. **Show All**
  takes back the filter of a column as well. A loss of routes that is over is no red card any
  more and says since when. Packets that are discarded after a reboot count. A file saved from a
  report page begins with one line more and has the day of its time, also after midnight;
  Hardware has a last column **Reported** with the reason, Config Drift no **Diff**. The exports
  are as before, but that of Logs says `partial` when a switch did not answer.
- **Inventory** reads an address plan that has a sheet for each network. It had said of every
  switch of such a plan that it has no management address, and made no `devices.yaml`. A merged
  name, role or VRF counts for all of its rows, two tables beside each other are two,
  `65001.100` and `AS65101` are AS numbers, a role `TBD` is none, and what is not read is named.
  **Validate** checks the addresses, see
  [Inventory & Bootstrap](README.md#03a-inventory--bootstrap-admin-only). The preview of `topology.dot`
  says which cables are left out because the address plan does not call their ends switches: in
  one plan with roles `T0` and `Spine` those were 192 of 224, without a word. NFA keeps what it
  has read and not the workbook: upload an address plan once more and look at what it says now.
  The plan in use stays as it is until you choose the new one. Ask-AI finds the addresses of
  links, and an address written with its mask.
- **Telemetry**: Enable and Disable say on how many of the chosen switches they had an effect. A
  request that was refused, because a colleague saved something, read "Telemetry Disabled". The
  card, the chart and the table count the same drops, the charts take the highest switches and
  not the first twenty by name, go up to now, and show a day with a twelfth of the points: a
  large fabric cost the server half a gigabyte of memory for each chart. Enabled with a new
  collector address, a switch no longer sends to the old one as well. An address that was given
  up before this update is not known: write it behind the present one
  (`TELEMETRY_COLLECTOR_IP=NEW,OLD:4317` in `/etc/nfa.conf`), then enable the switches again.
  **Remove Stack** closes the page only when the stack is gone. The collector forgets a switch
  that is silent for 90 seconds, and not after five minutes: a pause was drawn as an outage and
  a burst. The alert `HighPacketDrops` can fire on Cumulus Linux 5.12, and `HighCrcOrFcsErrors`
  on 5.10 and 5.11: they added a counter that these releases do not have, and never fired there.
  `NoSwitchTelemetry` fired all the time where every switch is older than 5.13.
  The update brings the new settings and alerts unless you changed `otel-config.yaml` or
  `alert_rules.yaml`; beside a container they are taken over
  [by hand](DOCKER.md#streaming-telemetry). **Transceivers** says when the next scan can begin.
- **The container**: `TZ` works. Both Compose files passed it on, and the image had no time zone
  data: the summaries of 09:00 and 17:00 came at these hours in UTC. It needs the new image; NFA
  put into an old container from inside stays in UTC and says so in its log. An editor that
  holds `/etc/nfa.conf` open under its lock keeps nobody out any more; until it is closed the
  exports need a login and Cable Check is off.

## NFA 0.1.86 upgrade notes

What reports and messages say differently on a network that has not changed:

- **EVPN**: an L2 VNI that has no remote VTEP on a switch, while other switches carry
  it, is critical: the hosts behind that switch are cut off from the others. The BGP
  page lists it, the start page counts the switch, and a message goes out in both
  modes. It can name one that has been there for long.
- **Hardware**: a service that starts with the switch and does not run is named, `frr`
  and `switchd` as critical, `nvued`, `lldpd` and `clagd` as a warning. The export has
  a column `services` at its end. The summary names the switches with a critical part.
- **Routes**: a VRF that lost its BGP routes stops being an open issue when they are
  back, not a day later. The summary names such VRFs, ends of a link with different
  MTUs and critical EVPN Multihoming segments; it counted none of them.
- **Fabric check**: a port on which the bridge lacks a VLAN of its configuration is
  critical once two scans in a row see it.
- **BGP**: another neighbor that is lost while the switch is already critical sends a
  message of its own, and the summary names those that are lost. An established session
  that brings no prefixes any more is a warning, with the number it brought before.
- **Fewer messages**: none for a few PHY symbol errors, and no summary because one more
  port or sensor stands near its limit. What comes and goes is told once, and that it is
  over when it has stayed away for an hour; the immediate mode does not do that yet for
  optics, BER, link flaps and logs. Critical values are told as before.
- **Duplicate**: ten or more MACs of a VLAN that move between the same switches are one
  open issue and one message, a loop. They were red rows on that page only. Where
  duplicates are frozen, the loop stays open while FRR holds its addresses.
- **Open issues**: a log line that more than five switches wrote is one, not one each.
  FEC and autoneg mismatches of Fabric Check count now.
- **Predictive**: pause frames count from 100 a second on. Below that they are what a
  healthy lossless fabric has.
- **Timeline**: a broken MLAG pair, a cable in the wrong port, a port that the switch has
  shut, an optic that got worse and discards are events, when they begin and when they
  end. More than five ports of one switch are one event. What was wrong before the
  update began at a time nobody knows and has none.
- **Details**: what the reports say about the switch stands above its tabs.
- **Analysis Scope** takes a part of the switch name, or of its display name. Timeline, Routes, Config-Drift,
  Fabric-Check and LLDP Problems follow the scope now, with their files.

After a save the Ansible pages told to run **Deploy**,
which sends the file that **Generate** has written: without Generate the old one went
out, and the page said "Deploy Complete". Deploy asks now. If changes of the last
months were deployed that way, run **Generate** and **Diff** for all devices once:
what Diff shows has not reached the switches.

**Validate** compares a chosen device with all others. Until now devices were compared
only when none was chosen: it can name a loopback that two switches share for the
first time.

A save is refused in more cases than before, see
[From a save to the switch](README.md#from-a-save-to-the-switch). What the inventory holds
already stays as it is. Look once at the devices that have VRFs or VLANs from
`group_vars`: the first one that a page gave to such a device put a list of its own into
`host_vars`, which hides that of the group.

Look once at BGP profiles whose peer group got another name in **VRF Report**: until now
the group was written anew from what the form shows. Its password, `multihop_ttl`,
`bfd` profile and policies, and the settings of its peers, were gone without a word.

Look once at leaked subnets that one device should not have: until now every save of
such a VLAN, also of its description alone, wrote the subnet into the prefix-list of
each device with that list. **Leak To** in VLAN Report says how many are without it. On
the page of such a device in Fabric Config the box **Add Subnet to Leaking** is not
ticked; ticked, it gives the leak to this device alone.

A device with a folder `host_vars/<device>/` never got the VRFs and VLANs that a page
gave it: they are in `host_vars/<device>.yaml`, which Ansible does not read beside the
folder. The pages refuse that now and name the folder.

**Provision**: Inventory saves beside a `dhcpd.conf` that somebody changed by hand,
as long as its subnets and ranges can be read. A row without a MAC has a **DHCP** box:
cleared, a switch with a fixed address is monitored from that save on. **ZTP →
Generated Configs** has a **Del** for each file. The case of a serial number no longer
makes another switch. A switch that gets another name keeps its BMC mappings.

A cl-support bundle or a capture that somebody downloaded from a switch lay under
`/downloads/`, open to everybody with its address until the next download. It needs a
session now and is removed an hour later.

If you closed the public exports in `/etc/nginx/sites-available/nfa`: this update
writes that file again and keeps yours as `nfa.before-update`. Setup has a box for it
now, see [close the exports](README.md#close-the-exports), which later updates keep.

A page of another address, such as a portal, can no longer show NFA in a frame.

**Upload & restore** in Setup asks first, with what it is about to replace, and keeps
what was there on the server, in `nfa-before-restore-<date>.tar.gz`. That file
holds the private key of the collector.

A cabling plan can have more cables, or fewer, after it is uploaded once more: more
words for its columns are read, merged cells count for all of their rows, hidden
sheets are left out, and what is not read is named. The plan in use stays as it is.
In `/lldp_results/export_json` and `export_csv` a wrong cable (`WARNING`) stands
above a port without information (`NO INFO`), as on the page.

## NFA 0.1.85 upgrade notes

What reports and messages say differently on a network that has not changed:

- **Optical**: a Warning or Critical grade ends when the reading that gave it is
  0.5 dB, 3 °C, 0.03 V or 3 % of the bias current inside its limit. A module at a
  limit passed it both ways all day, each time with a message. A module that is
  just inside its limit during the update can send one more "Recovered" and
  "Warning".
- **Hardware**: the same for a temperature, the memory, a disk and the efficiency
  of a supply, 3 °C or 3 % inside the limit, and for the CPU load, a tenth of
  the limit. One switch at a limit could send a new summary every half hour.
- **BER**: a port with a Warning or Critical bit error rate keeps that grade, with
  the time of its reading, in a scan that could not read it, for up to a day. It
  was **Not Graded** in between.
- **Predictive**: a bit error rate that climbs for hours counts also when NFA
  scans every ten minutes, from about three hours after the update on. The
  history held too short a time for it. **Raw Status** of a port with ECN marks
  and pause frames is a warning, as on the PFC/ECN page, and no longer critical.
- **Tracepath**: a path is **Inferred** and no longer **Partial** when the only
  reason was a port without a neighbor somewhere in the fabric.
- **Logs** and **Timeline**: the switches with the worst log lines stand first. A
  flapping port is a critical event from the limit of the Link Flap page on, twenty
  flaps in an hour; five in one collection were.
- **Download CSV**: a name that Excel would take for a formula gets an apostrophe
  in front, on every page. The file of the Timeline names every device of a group,
  the MAC and ARP files of Search have every address.
- **Duplicate**: a loop on a link is called **Possible loop** also when FRR has
  already flagged the addresses in it. It was a list of single conflicts.
- **Slack**: a mode written as `Summary` or `change-only` and a summary time without
  quotation marks, `17:00`, count in `notifications.yaml`. A server that ignored
  them starts to send.
- **Ask-AI**: the hourly report is told by name which switch, cable, neighbor or
  module is in trouble. In a fabric with much RoCE traffic it hears of real
  events again: ECN marks and pause frames had filled its timeline. It is
  written anew less often, because an event that is a day old is no change. On a
  network where nothing happens the old text can stay for six hours after the
  update.
- **Transceivers**: a model that Setup, step 8, was told to skip as `SN2410`
  counts now, not only as `2410`. Its switch is no longer read.

A save of `devices.yaml` on the Setup page is refused for a line the wrong way
round (`leaf-01: 192.0.2.1`), for a switch that stands beside `devices:` and not
under it, and for keys that NFA never read, such as `user:` or `Role:`. So is a save
of `devices.yaml`, `topology.dot` or `topology_config.yaml`, on every page, while the
text has a `�` in it: a character that could not be read, because the file is not
saved as UTF-8. A file that is in use goes on being read. `send-cmd` and `pping` do
nothing when they do not know an argument; they ran against all switches.

If you changed `/etc/nginx/sites-available/nfa`, to close the public exports or to
add TLS: every update until now wrote that file again and did not say so. Look
whether your lines are still there. From this version on an update keeps a file
that you changed as `nfa.before-update` beside the new one and names it at the end.

If you stopped the DHCP server of a container on the **Provision** page: every
version until now answered "dhcpd did not stop" and did not record it, so the server
runs again after this update. Press **Stop** once more.

If you had reserved an address in `/etc/dhcp/dhcpd.hosts` by hand, for a console
server for example: a change of any switch in **Inventory** deleted it until now.
Look whether it is still there. From this version on it stays.

Predictive reads the histories of a large fabric with up to eight processors of
the server. With 570 switches and RoCE traffic that part of a scan took seven
minutes, with four processors it takes three.

## NFA 0.1.84 upgrade notes

Update soon: this version closes a hole that all earlier ones have. The name
that a server sends with LLDP stood in the BER page as it came, and the host
name of a BGP neighbor in the page of a switch. A name made for that purpose
could run a script in the browser of the administrator who opened the page, with
everything an administrator may do. Names are text on every page now. Also, the
session of a deleted account could stay open when the account had signed in with
its name in another spelling.

What the reports say differently after the first scan, on a network that has not changed:

- **BER**: a port is graded by the share of its frames that had errors: a
  warning from 1 in 1,000,000 on, critical from 1 in 10,000, both from 10
  errored frames on. Before, a port had to lose several frames in a hundred, so
  one with bad frames can be a warning for the first time. On Cumulus Linux
  5.11 and earlier the bit error rate itself is read since 0.1.83. A port near
  a limit no longer changes with every scan: its grade stays until a tenth of
  the errored frames is left, or the bit error rate is below half its limit. A port
  with little traffic keeps its last grade for up to a day, so fewer ports are
  **Not Graded**.
- **Hardware**: a switch is a warning when its clock is not synchronized or
  when `/` or `/var` is 90 % full, critical from 95 %. Where the switches
  reach no time server, all of them are a warning until they do.
- **Optical and PFC/ECN**: a switch with Cumulus Linux 5.11.0 to 5.11.4 is left
  out, because reading a module there can stop the switch. Both pages and
  **Transceivers** name it.
- **Open Issues** on the dashboard is lower: a switch that does not answer is
  one issue, a changed configuration none. An MLAG pair that is broken or has
  a warning counts.
- **Routes**: a VRF that lost all its BGP routes stays critical until some are
  back, for a week at most.
- **Alerts**: the same alert on more than five switches in one scan is one
  message, and so is its end.
- **Download CSV**: in a browser whose language writes a decimal comma the
  files have semicolons and decimal commas. The CSV addresses for programs are
  unchanged.
- **ZTP**: an update keeps the ZTP script of the server. The one of earlier
  versions fails on a new switch that comes with Cumulus Linux 5.7 or older:
  open **Provision → ZTP**, press **Apply to Script** and **Save** once.

## LLDPq 4.3.1 upgrade notes

Operators upgrading existing LLDPq history from 4.3.1 or earlier saw these changes on the first collection runs. A fresh NFA 0.1.0 installation starts with the updated analyzers.

- **Optical grading**: ports whose module prints a valid limit table are
  graded by the module's own limits (see
  [Optical module limits](README.md#optical-module-limits)), so the Warning, Critical
  and Good counts shift once. An optic at 60-70 °C, a TX power above 3 dBm or
  a long-reach RX below -14 dBm is no longer Warning or Critical when the
  module's limits allow it, and a lane beyond the module's own limits now is.
  On CMIS modules a bias alarm flag that is On while the measured bias is
  inside the module's limit is Warning instead of Critical.
- **Link margin**: for modules that print a valid RX table, `link_margin_db`
  changes once because it is now counted from the module's RX low alarm
  instead of -14 dBm. The stored history is restated to the new level, so
  trend views such as the Ask-AI timeline see no step.
- **Optical rows**: active optical cables appear as new optical ports. Copper
  cables and copper SFPs that were listed as Unknown disappear. A link-up
  port is never Down: a link-up breakout sub-port whose own receive lanes are
  dark is Critical, and a power side the module does not monitor shows N/A
  instead of a Critical -40 dBm (TX) or a Down row (RX). A link-up port that
  delivered diagnostics before and whose module stopped answering is an
  Unknown row (see [Optical port states](README.md#optical-port-states)).
- **Optical export**: six columns are appended (`rx_lane_ids`, `tx_lane_ids`,
  `bias_lane_ids`, `rx_power_lane`, `tx_power_lane`, `bias_current_lane`),
  and `counts` gains `critical_findings`, `warning_findings` and
  `unplugged_modules`. In the CSV a lane-list cell that begins with a minus
  sign is no longer prefixed with `'`, and a semicolon inside an `anomalies`
  message is written as a comma.
- **Link Flap**: the page can list fewer ports than before. Rows of VLAN
  sub-interfaces disappear at the first complete collection of each switch,
  rows of ports that an earlier breakout change removed at the second one,
  and Total Ports and Stability Ratio change accordingly. Link-flap events
  that were already published for sub-interfaces stay on the Timeline until
  they age out (30 days, or earlier once the 500-event cap is reached).
- **BER**: rows of VLAN sub-interfaces disappear and the port total drops.
  The **Awaiting Sample** card is now **Not Graded** and shows how many of
  its ports are awaiting a sample and how many are idle; unused or down ports
  carry the badge `IDLE`. The export gains the `sample_status` value `idle`
  and the count `idle`.
- **Alerts**: summary mode sends one extra summary because the format of the
  stored change signature changed. BER ports awaiting a traffic sample no
  longer turn the summary into a warning, and unplugged optics read
  `N ports with an expected module unplugged`. Immediate mode sends one
  `BER Recovered` for each switch that idle ports had held in `BER Warning`,
  and one `Optical Warning` for each switch where a warning sits next to a
  link-down, unplugged or unreadable port.
- **Transceiver**: **Total Modules**, the firmware distribution and the
  coverage badges count each physical module once, so on a fabric with
  breakout ports the numbers drop (a cage split 4x was 4 and is 1). The page
  and the Ask-AI summary re-total an existing inventory at once; the public
  export shows the new totals and the `module` column after the next
  transceiver scan.
- **Duplicate**: a MAC seen through an inter-switch link is no longer a
  **Confirmed MAC conflict**, so that counter can drop. MACs whose ports
  cannot be shown to be edge ports are listed as WARNING under the new
  **MAC seen on several switches** card. The rule reads
  `lldp-results/lldp_neighbors.json`: while that file is missing or older
  than 24 hours, a real duplicate MAC on two host ports is reported in this
  WARNING class instead of CRITICAL. Trunk ports disappear from
  **Owner (local)** of duplicate-IP rows, and a gateway address that an L2
  switch learns on its uplinks stays an expected gateway row (see
  [02e]).
- **Design vs Actual and generated topology**: on the LLDP **Results** page a
  neighbor on a different breakout leg than the design names is now a
  `Mismatch`, and a leg without a design row shows `Design Unresolved`.
  **Generate topology.dot** on the Inventory page can produce other sub-port
  names than before for switches that mix breakout widths and for unsplit
  ports written `X/1/1`, and **Validate** can report
  `breakout-width-ambiguous` and `breakout-mixed-width` (see [03a]).
- **Device lists**: a device whose inline role contains `-` or `.`
  (`@border-leaf`) is listed under its hostname and grouped by its role; the
  device pickers could list it ungrouped with the tag in its name. Roles are
  shown in lower case. The LLDP tab of the Search page lists ports in natural
  order.
- **Setup**: the optical margin field accepts 0 to 30 dB. A
  `notifications.yaml` that holds a value outside that range cannot be saved
  from the Notifications form, or restored from a bundle, until the value is
  corrected; the optical analysis ignores a negative value, keeps 3 dB and
  now says so in its output.
- **Fabric check**: VLAN sub-interfaces are no longer part of the per-port
  data, so they drop out of the MTU distribution.

## LLDPq 4.2.x upgrade notes

These notes describe existing LLDPq installations that were upgraded from 4.2.x or earlier. NFA 0.1.0 includes the later behavior from its first installation.

- **ZTP script**: a script saved by 4.2.x still carries the `cumulus` password
  in clear text. Open **Provision → ZTP** and press **Save** once to store it
  as a hash (see [ZTP Tab](README.md#ztp-tab)).
- **Ask-AI with Ollama**: the report published at `/ai/export_json` stays as
  the earlier version wrote it, unmasked, until the next saved analysis. Run
  **Analyze** once.
- **Ask-AI job files**: job files created by older LLDPq releases could retain the admin's session cookie for 24 hours. Logging out invalidates the session.
- **Scripts that read `/configs/`, `/hstr/` or `/monitor-results/`** without
  a login now get HTTP 401; see [authentication](README.md#10-authentication).
