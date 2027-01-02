/* Topology v2: what the analyses say about one device. Pure functions, no DOM
 * and no network, so the page (v2.html) and the tests run the same code.
 *
 * Every document read here is one the pipeline already publishes after each
 * run (monitor-results/export/<domain>.json and friends). Any of them may be
 * missing or refused; what is missing is left out of the panel, never guessed.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory();
    else root.TopologyV2Details = factory();
})(typeof self !== 'undefined' ? self : this, function () {
    'use strict';

    // Where the page gets each document from.
    const SOURCES = {
        bgp: '/monitor-results/export/bgp.json',
        hardware: '/monitor-results/export/hardware.json',
        flap: '/monitor-results/export/flap.json',
        ber: '/monitor-results/export/ber.json',
        optical: '/monitor-results/export/optical.json',
        mh: '/monitor-results/export/evpn-mh.json',
        mlag: '/monitor-results/summary/evpn-mh-summary.json',
        drift: '/monitor-results/export/config-drift.json',
        routes: '/monitor-results/export/routes.json',
        logs: '/monitor-results/log_summary.json',
        fabric: '/monitor-results/export/fabric-check.json',
        duplicate: '/monitor-results/export/duplicate.json',
        loops: '/monitor-results/summary/duplicate-summary.json',
        pfc: '/monitor-results/summary/pfc-ecn-summary.json',      // the ports that discard; the export has every port
        assets: '/assets-api',
        locations: '/inventory-api.sh?action=device-locations',
    };
    // The page a finding of each domain is read on.
    const PAGES = {
        bgp: '/monitor-results/bgp-analysis.html',
        hardware: '/monitor-results/hardware-analysis.html',
        flap: '/monitor-results/link-flap-analysis.html',
        ber: '/monitor-results/ber-analysis.html',
        optical: '/monitor-results/optical-analysis.html',
        mh: '/monitor-results/evpn-mh-analysis.html',
        mlag: '/monitor-results/evpn-mh-analysis.html?view=mlag',
        routes: '/monitor-results/routes-analysis.html',
        drift: '/monitor-results/config-drift-analysis.html',
        logs: '/monitor-results/log-analysis.html',
        wiring: '/lldp.html',
        fabric: '/monitor-results/fabric-check-analysis.html',
        duplicate: '/monitor-results/duplicate-analysis.html',
        pfc: '/monitor-results/pfc-ecn-analysis.html',
    };
    const LINK_CHECKS = { 'mtu-mismatch': 'MTU mismatch', 'speed-mismatch': 'Speed mismatch', 'fec-mismatch': 'FEC mismatch',
                          'autoneg-mismatch': 'Autonegotiation mismatch', 'config-mtu-mismatch': 'Running MTU is not the configured one',
                          'vlan-missing': 'VLAN missing', 'maintenance-mode': 'In maintenance mode',
                          'not-the-same': 'Not as on the other switches', 'used-twice': 'Also of another switch',
                          'address-missing': 'Address missing', 'rule-by-hand': 'Firewall rule typed by hand', 'route-by-hand': 'Route typed by hand',
                          'kernel-setting': 'Kernel setting differs from its file', 'frr-differs': 'FRR differs from its file',
                          'host-elsewhere': 'Own host routed to another switch', 'file-by-hand': 'File changed by hand', 'not-saved': 'Applied and not saved',
                          'interface-shut': 'Interface shut by hand', 'gateway-mac': 'Gateway with another MAC address', 'mlag-priority': 'MLAG priority differs from its file',
                          'arp-suppression': 'ARP suppression is off', 'other-name': 'Switch calls itself by another name' };
    // On one port, and not about the whole switch
    const ON_A_PORT = /-mismatch$|^(vlan|address)-missing$|^rule-by-hand$|^host-elsewhere$|^interface-shut$/;
    const few = (names) => names.slice(0, 3).join(', ') + (names.length > 3 ? ' and ' + (names.length - 3) + ' more' : '');
    const LEVEL_RANK = { unknown: 0, ok: 1, info: 1, warn: 2, crit: 3 };
    const LEVEL_LABEL = { ok: 'ok', warn: 'warning', crit: 'critical', unknown: 'no analysis data' };
    // A device reports these when it has nothing to say (a virtual switch).
    const EMPTY_VALUES = new Set(['', '-', 'n/a', 'na', 'none', 'unknown', 'no-info', 'not-specified', 'not specified']);

    const text = (value) => (value == null ? '' : String(value).trim());
    const upper = (value) => text(value).toUpperCase();
    const meaningful = (value) => (EMPTY_VALUES.has(text(value).toLowerCase()) ? '' : text(value));
    // "up-10-weeks-12-hours-8-minutes" -> "10 weeks 12 hours 8 minutes"
    const uptimeText = (value) => meaningful(value).replace(/[-_]+/g, ' ').replace(/^up\s+/i, '').trim();
    const rowsOf = (doc) => (doc && Array.isArray(doc.rows) ? doc.rows : []);
    const count = (number, one, many) => number + ' ' + (number === 1 ? one : (many || one + 's'));
    const worse = (a, b) => (LEVEL_RANK[b] > LEVEL_RANK[a] ? b : a);
    // WARNING / CRITICAL in whatever case and wording a domain uses.
    const levelOf = (value) => {
        const word = upper(value);
        if (word.includes('CRIT')) return 'crit';
        if (word.includes('WARN')) return 'warn';
        return '';
    };
    // An analysis that could not tell writes UNKNOWN (or nothing). That is
    // not a clean result, so it never makes a device "ok".
    const judged = (value) => !!upper(value) && upper(value) !== 'UNKNOWN';
    // What the EVPN-MH analysis writes where it found no second device.
    const deviceName = (value) => (/^(not discovered|[-\u2014])$/i.test(text(value)) ? '' : text(value));
    const epochOf = (doc) => {
        if (!doc) return 0;
        const stamp = doc.generated_epoch != null ? doc.generated_epoch
            : doc.generated_at != null ? doc.generated_at : doc.timestamp;
        if (typeof stamp === 'number' && Number.isFinite(stamp)) return stamp;
        const parsed = Date.parse(text(stamp));
        return Number.isFinite(parsed) ? parsed / 1000 : 0;
    };
    // "ns-spine-01(swp41s0) [IPv4 Unicast]", "exit / external-fw-01(10.9.1.4)"
    const peerName = (neighbor) => text(neighbor).split('(')[0].split(' / ').pop().trim();
    // "ns-spine-01(swp41s0) [IPv4 Unicast]" -> "swp41s0": the port of an
    // unnumbered session, the address of a numbered one
    const peerPort = (neighbor) => { const found = /\(([^)]*)\)/.exec(text(neighbor)); return found ? found[1].trim() : ''; };

    // One pass over the documents: what each of them says about each device.
    const index = (sources) => {
        const src = sources || {};
        const devices = new Map(), lower = new Map(), seenAs = new Map();
        // One entry per device whatever the case a document spells it in.
        const at = (name) => {
            const given = text(name);
            if (!given) return null;
            const key = lower.get(given.toLowerCase()) || given;
            if (!devices.has(key)) {
                devices.set(key, { name: key, domains: new Set() });
                lower.set(key.toLowerCase(), key);
            }
            return devices.get(key);
        };
        const mark = (name, domain) => {
            const device = at(name);
            if (device) device.domains.add(domain);
            return device;
        };

        rowsOf(src.bgp).forEach((row) => {
            const device = mark(row.device, 'bgp');
            if (!device) return;
            const bgp = device.bgp || (device.bgp = { sessions: new Map(), families: new Set() });
            // Two unnumbered sessions to one spine are two sessions: the
            // port tells them apart. The address families of one session
            // share it and stay one.
            const key = text(row.vrf) + '|' + (text(row.neighbor_ip) || peerName(row.neighbor))
                + '|' + (text(row.interface) || peerPort(row.neighbor));
            const session = bgp.sessions.get(key) || { established: true, unread: false, lost: false, level: 'ok' };
            // The state was not read: neither up nor down.
            if (!judged(row.state)) session.unread = true;
            else if (upper(row.state) !== 'ESTABLISHED') {
                session.established = false;
                // One that waits for its other end to be built is no session that is down
                if (upper(row.health) !== 'WAITING') session.lost = true;
            }
            session.level = worse(session.level, levelOf(row.health) || 'ok');
            bgp.sessions.set(key, session);
            if (text(row.address_family)) bgp.families.add(text(row.address_family));
            // The AS a neighbour is seen with is that neighbour's own AS.
            const peer = peerName(row.neighbor), number = Number(row.asn);
            if (peer && Number.isFinite(number) && number > 0) {
                if (!seenAs.has(peer)) seenAs.set(peer, new Set());
                seenAs.get(peer).add(number);
            }
        });

        rowsOf(src.hardware).forEach((row) => {
            const device = mark(row.device, 'hardware');
            if (device) {
                device.hardware = { health: upper(row.health), memory: row.memory_pct, cpu: row.cpu_temp_c,
                                    stopped: text(row.services) === 'All services run' ? '' : text(row.services) };
            }
        });

        // VNIs without a remote VTEP, though other switches have them
        const evpn = src.bgp && src.bgp.extra && src.bgp.extra.evpn;
        ((evpn && evpn.isolated_vnis) || []).forEach((row) => {
            const device = mark(row.device, 'bgp');
            if (device) (device.isolated || (device.isolated = [])).push(...row.vnis);
        });

        const perPort = (rows, domain, field) => rows.forEach((row) => {
            const device = mark(row.device, domain);
            if (!device) return;
            const tally = device[domain] || (device[domain] = { ports: 0, warn: 0, crit: 0, down: 0, judged: 0 });
            tally.ports += 1;
            const level = levelOf(row[field]);
            if (level) tally[level] += 1;
            // A module with a dark receiver on a link that is down: no
            // finding of its own, and no proof of a good module either.
            if (upper(row[field]) === 'DOWN') tally.down += 1;
            else if (judged(row[field])) tally.judged += 1;
            if (domain === 'flap' && /^peerlink/i.test(text(row.interface))) device.peerlink = true;
        });
        perPort(rowsOf(src.flap), 'flap', 'status');
        perPort(rowsOf(src.ber), 'ber', 'status');
        perPort(rowsOf(src.optical), 'optical', 'health');

        rowsOf(src.mh).forEach((row) => {
            [['device_a', 'bond_a', 'device_b', 'bond_b'], ['device_b', 'bond_b', 'device_a', 'bond_a']].forEach((side) => {
                const device = mark(deviceName(row[side[0]]), 'mh');
                if (!device) return;
                (device.mh || (device.mh = [])).push({
                    esi: text(row.esi), bond: text(row[side[1]]), peer: deviceName(row[side[2]]),
                    peerBond: deviceName(row[side[3]]), status: text(row.status), reason: text(row.reason),
                    // "partial_data": one of the devices was not read.
                    level: upper(row.status) === 'HEALTHY' ? 'ok' : (levelOf(row.status) || 'unknown'),
                });
            });
        });

        // The pairs with a finding: {switches, severity, cause}
        ((src.mlag && src.mlag.mlag_open) || []).forEach((pair) => {
            (pair.switches || []).forEach((name) => {
                const device = mark(name, 'mlag');
                if (device) device.mlag = { peer: pair.switches.filter((other) => other !== name).join(', '),
                    level: levelOf(pair.severity) || 'warn', cause: text(pair.cause) };
            });
        });

        rowsOf(src.drift).forEach((row) => {
            const device = mark(row.device, 'drift');
            if (!device) return;
            const seen = text(row.detected_at);
            if (!device.drift || seen > device.drift.at) {
                device.drift = { at: seen, added: Number(row.lines_added) || 0, removed: Number(row.lines_removed) || 0 };
            }
        });

        rowsOf(src.routes).forEach((row) => {
            const device = mark(row.device, 'routes');
            if (!device) return;
            const routes = device.routes || (device.routes = { vrfs: 0, total: 0, bgp: 0, ecmp: 0 });
            // The analysis writes a note at the table of a switch that it read only where routes were lost
            if (text(row.note) && upper(row.status) === 'CURRENT') {
                (device.lost || (device.lost = [])).push('VRF ' + text(row.vrf) + ': ' + text(row.note));
            }
            routes.vrfs += 1;
            routes.total += Number(row.routes_total) || 0;
            routes.bgp += Number(row.bgp_routes) || 0;
            routes.ecmp = Math.max(routes.ecmp, Number(row.max_ecmp_width) || 0);
        });

        rowsOf(src.fabric).forEach((row) => {
            ['a', 'b'].forEach((side) => {
                const device = mark(row['device_' + side], 'fabric');
                if (device) (device.links || (device.links = [])).push({ check: text(row.check), port: text(row['port_' + side]), level: levelOf(row.severity) || 'warn' });
            });
        });
        // Two switches back each other up only where both have the VLANs of the segment on their bond
        devices.forEach((device) => (device.mh || []).forEach((segment) => {
            const bond = segment.peerBond || segment.bond, other = segment.peer && devices.get(lower.get(segment.peer.toLowerCase()));
            if (!other || !(other.links || []).some((link) => link.check === 'vlan-missing' && link.port === bond)) return;
            segment.alone = 'no backup: ' + segment.peer + ' lacks a VLAN on ' + bond;
            segment.level = worse(segment.level, 'warn');
            segment.reason = segment.bond + ' has ' + segment.alone;
        }));
        // The export has MACs that only moved and hosts without DHCP as well (nfa/device_reports.py)
        rowsOf(src.duplicate).filter((row) => row.finding_type === 'ip' || row.kind === 'confirmed').forEach((row) => {
            text(row.hosts).split(/\s+/).forEach((name) => {
                const device = levelOf(row.severity) && mark(name, 'duplicate'), list = row.finding_type === 'ip' ? 'twice' : 'macs';
                if (device) (device[list] || (device[list] = [])).push({ address: text(row.address), level: levelOf(row.severity) });
            });
        });
        ((src.loops || src.duplicate || {}).open_loops || []).forEach((loop) => (loop.switches || []).forEach((name) => {
            const device = mark(name, 'duplicate');
            if (device) (device.loops || (device.loops = [])).push({ vlans: loop.vlans || [], others: loop.switches.filter((other) => other !== name) });
        }));
        rowsOf(src.pfc).forEach((row) => {
            // One of the two counters unknown: the export has no exact number then, only "at least"
            const device = mark(row.device, 'pfc'), lost = Number(row.loss_delta) || Number(row.loss_minimum) || 0;
            if (device && lost > 0) (device.discards || (device.discards = [])).push({ port: text(row.interface), lost });
        });

        const logCounts = src.logs && src.logs.device_counts;
        if (logCounts && typeof logCounts === 'object') {
            Object.keys(logCounts).forEach((name) => {
                const counts = logCounts[name] || {}, device = mark(name, 'logs');
                if (device) {
                    device.logs = {
                        critical: Number(counts.critical) || 0, error: Number(counts.error) || 0,
                        warning: Number(counts.warning) || 0,
                    };
                }
            });
        }

        if (src.assets && src.assets.success === true) {
            rowsOf(src.assets).forEach((row) => {
                const device = at(row.device_name);
                if (!device) return;
                device.assets = { role: meaningful(row.role), uptime: uptimeText(row.uptime),
                                  status: upper(row.status) };
            });
        }
        const places = src.locations && src.locations.success !== false && src.locations.locations;
        if (places && typeof places === 'object') {
            Object.keys(places).forEach((name) => {
                const place = places[name] || {}, device = at(name);
                if (device) device.place = { rack: meaningful(place.rack), unit: meaningful(place.unit) };
            });
        }

        seenAs.forEach((numbers, name) => {
            const key = devices.has(name) ? name : lower.get(name.toLowerCase());
            // Seen with two numbers (local-as, two fabrics sharing a name): say nothing.
            if (key && numbers.size === 1) devices.get(key).asn = Array.from(numbers)[0];
        });

        const generated = {};
        ['bgp', 'hardware', 'flap', 'ber', 'optical', 'mh', 'mlag', 'drift', 'routes', 'logs', 'fabric', 'duplicate', 'pfc'].forEach((domain) => {
            const stamp = epochOf(src[domain]);
            if (stamp) generated[domain] = stamp;
        });
        const stamps = Object.keys(generated).map((domain) => generated[domain]);
        return { devices, lower, generated, analysed: stamps.length ? Math.max.apply(null, stamps) : 0 };
    };

    const lookup = (idx, name) => {
        if (!idx || !idx.devices) return null;
        return idx.devices.get(name) || idx.devices.get(idx.lower.get(text(name).toLowerCase())) || null;
    };

    // The panel's view of one device. `wiring` is what the drawing itself knows:
    // { problems, missing, unread, unreachable }.
    const device = (idx, name, wiring) => {
        const found = lookup(idx, name), wire = wiring || {};
        const findings = [], add = (level, domain, message) => {
            findings.push({ level, domain, text: message, href: PAGES[domain] || '' });
        };
        // The analyses that looked at this device and could not tell.
        const open = [];

        if (wire.unreachable) add('crit', 'wiring', 'Unreachable in the last LLDP collection');
        if (wire.problems) {
            add(wire.missing ? 'crit' : 'warn', 'wiring', count(wire.problems, 'link') + ' with a wiring problem');
        }
        if (wire.unread) add('info', 'wiring', count(wire.unread, 'link') + ' not read in the last LLDP collection');
        if (found && found.bgp) {
            let crit = 0, warn = 0, unread = 0;
            found.bgp.sessions.forEach((session) => {
                if (session.level === 'crit') crit += 1; else if (session.level === 'warn') warn += 1;
                else if (session.unread && session.established) unread += 1;
            });
            if (crit || warn) {
                add(crit ? 'crit' : 'warn', 'bgp', 'BGP: ' + [crit ? crit + ' critical' : '', warn ? warn + ' warning' : '']
                    .filter(Boolean).join(', ') + ' of ' + count(found.bgp.sessions.size, 'session'));
            }
            if (unread) {
                open.push('BGP');
                add('info', 'bgp', 'BGP: state not known for ' + unread + ' of ' + count(found.bgp.sessions.size, 'session'));
            }
        }
        if (found && found.isolated) {
            const many = found.isolated.length > 1;
            add('crit', 'bgp', (many ? found.isolated.length + ' VNIs reach' : 'VNI ' + found.isolated[0] + ' reaches') + ' no other switch');
        }
        if (found && found.hardware && levelOf(found.hardware.health)) {
            add(levelOf(found.hardware.health), 'hardware', 'Hardware health ' + found.hardware.health.toLowerCase()
                + (found.hardware.stopped ? ': ' + found.hardware.stopped : ''));
        } else if (found && found.hardware && !judged(found.hardware.health)) {
            open.push('hardware');
            add('info', 'hardware', 'Hardware health not known: a sensor reading is missing');
        }
        [['flap', 'flapping'], ['ber', 'with bit errors'], ['optical', 'with an optical finding']].forEach((entry) => {
            const tally = found && found[entry[0]];
            if (!tally || !(tally.crit + tally.warn)) return;
            add(tally.crit ? 'crit' : 'warn', entry[0], count(tally.crit + tally.warn, 'port') + ' ' + entry[1]
                + (tally.crit && tally.warn ? ' (' + tally.crit + ' critical)' : ''));
        });
        if (found && found.optical && found.optical.down) {
            add('info', 'optical', count(found.optical.down, 'module') + ' without light on a link that is down');
        }
        if (found && found.mh) {
            const unread = found.mh.filter((segment) => segment.level === 'unknown');
            if (unread.length) {
                open.push('EVPN-MH');
                add('info', 'mh', count(unread.length, 'Ethernet segment') + ' not fully read: ' + (unread[0].reason || unread[0].status));
            }
            const bad = found.mh.filter((segment) => LEVEL_RANK[segment.level] > 1);
            if (bad.length) {
                add(bad.some((segment) => segment.level === 'crit') ? 'crit' : 'warn', 'mh',
                    count(bad.length, 'Ethernet segment') + ' not healthy: ' + (bad[0].reason || bad[0].status));
            }
        }
        if (found && found.mlag) {
            add(found.mlag.level, 'mlag', 'MLAG' + (found.mlag.peer ? ' with ' + found.mlag.peer : '') + ': ' + found.mlag.cause);
        }
        if (found && found.lost) {
            const lost = found.lost;
            add('crit', 'routes', lost[0] + (lost.length > 1 ? ', and ' + count(lost.length - 1, 'VRF') + ' more' : ''));
        }
        if (found && found.links) {
            Object.keys(LINK_CHECKS).forEach((check) => {
                const links = found.links.filter((link) => link.check === check);
                if (links.length) {
                    add(links.some((link) => link.level === 'crit') ? 'crit' : 'warn', 'fabric',
                        LINK_CHECKS[check] + (ON_A_PORT.test(check) ? ' on ' : ': ') + few(links.map((link) => link.port)));
                }
            });
        }
        if (found && found.twice) {
            const active = found.twice.filter((address) => address.level === 'crit'), listed = active.length ? active : found.twice;
            add(active.length ? 'crit' : 'warn', 'duplicate', (active.length ? 'Duplicate IP ' : 'Duplicate IP, quiet now: ') + few(listed.map((address) => address.address)));
        }
        if (found && found.macs) {
            add('crit', 'duplicate', 'Duplicate MAC ' + few(found.macs.map((mac) => mac.address)));
        }
        ((found && found.loops) || []).forEach((loop) => {
            add('crit', 'duplicate', 'Possible loop in ' + few(loop.vlans) + ' with ' + few(loop.others));
        });
        if (found && found.discards) {
            const lost = found.discards.reduce((sum, port) => sum + port.lost, 0);
            add('crit', 'pfc', (lost === 1 ? '1 packet' : lost.toLocaleString('en-US') + ' packets') + ' discarded on ' + few(found.discards.map((port) => port.port)));
        }
        if (found && found.logs && found.logs.critical) {
            // Log lines are history, not state: they flag the device, not fail it.
            add('warn', 'logs', count(found.logs.critical, 'critical log message'));
        }
        if (found && found.drift && found.drift.at) {
            add('info', 'drift', 'Configuration change detected ' + found.drift.at.slice(0, 16)
                + ' server time (+' + found.drift.added + ' −' + found.drift.removed + ' lines)');
        }

        // "ok" takes at least one analysis that looked and found nothing.
        // Route tables, log lines and configuration changes judge no device.
        const clean = !!found && ((found.hardware && judged(found.hardware.health))
            || (found.bgp && Array.from(found.bgp.sessions.values()).some((session) => !session.unread))
            || ['flap', 'ber', 'optical'].some((domain) => found[domain] && found[domain].judged)
            || (found.mh && found.mh.some((segment) => segment.level !== 'unknown')));
        let level = clean ? 'ok' : 'unknown';
        findings.forEach((finding) => { if (LEVEL_RANK[finding.level] > 1) level = worse(level, finding.level); });
        const problems = findings.filter((finding) => LEVEL_RANK[finding.level] > 1).length;

        let routing = null;
        if (found && (found.bgp || found.routes || found.asn)) {
            let established = 0, unread = 0, waiting = 0;
            if (found.bgp) {
                found.bgp.sessions.forEach((session) => {
                    if (!session.established) waiting += session.lost ? 0 : 1;
                    else if (session.unread) unread += 1; else established += 1;
                });
            }
            routing = {
                asn: found.asn || null,
                sessions: found.bgp ? { total: found.bgp.sessions.size, established, unread, waiting,
                                        down: found.bgp.sessions.size - established - unread - waiting } : null,
                families: found.bgp ? Array.from(found.bgp.families).sort() : [],
                routes: found.routes || null,
            };
        }
        const peers = found && found.mh
            ? Array.from(new Set(found.mh.map((segment) => segment.peer).filter(Boolean))).sort() : [];
        return {
            level, label: LEVEL_LABEL[level] + (problems ? ' · ' + count(problems, 'finding') : '')
                + (level === 'ok' && open.length ? ' · ' + open.join(' and ') + ' not known' : ''),
            findings, routing,
            role: found && found.assets ? found.assets.role : '',
            uptime: found && found.assets ? found.assets.uptime : '',
            rack: found && found.place ? found.place.rack : '',
            unit: found && found.place ? found.place.unit : '',
            segments: found && found.mh ? found.mh.slice() : [],
            peers,
            logs: found && found.logs ? found.logs : null,
            analysed: idx ? idx.analysed : 0,
        };
    };

    // Bond rows for the panel from the device's own scan table
    // (monitor-results/fabric-tables/<device>.json). `neighbours` maps a local
    // port to the device cabled to it.
    const bonds = (table, segments, neighbours) => {
        const members = table && table.bonds && typeof table.bonds === 'object' ? table.bonds : {};
        const bySegment = new Map();
        (segments || []).forEach((segment) => { if (segment.bond) bySegment.set(segment.bond, segment); });
        const names = new Set(Object.keys(members));
        bySegment.forEach((segment, bond) => names.add(bond));
        const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });
        return Array.from(names).sort(collator.compare).map((bond) => {
            const ports = Array.isArray(members[bond]) ? members[bond].map(text).filter(Boolean) : [];
            const segment = bySegment.get(bond);
            if (segment) {
                if (segment.alone) return { bond, ports, kind: '', peer: '', level: segment.level, note: 'EVPN-MH, ' + segment.alone };
                return { bond, ports, kind: 'es', peer: segment.peer, level: segment.level,
                         note: segment.peer ? 'EVPN-MH with ' + segment.peer : 'EVPN-MH, no peer seen' };
            }
            if (/^peerlink/i.test(bond)) {
                const peer = Array.from(new Set(ports.map((port) => neighbours && neighbours.get(port)).filter(Boolean)));
                return { bond, ports, kind: 'mlag', peer: peer.join(', '), level: 'ok',
                         note: peer.length ? 'MLAG peer link to ' + peer.join(', ') : 'MLAG peer link' };
            }
            return { bond, ports, kind: '', peer: '', level: 'ok', note: '' };
        });
    };
    const loopback = (table) => (table && Array.isArray(table.loopbacks)
        ? table.loopbacks.map(text).filter(Boolean).join(', ') : '');

    // Redundancy pairs to mark on the drawing: two devices sharing Ethernet
    // segments, or two devices that both carry a peer link and are cabled to
    // each other. `linked(a, b)` says whether the drawing has a link between
    // them, `drawn(name)` how the drawing spells a name (the analyses may
    // write it in another case).
    const pairs = (idx, linked, drawn) => {
        const out = new Map();
        if (!idx || !idx.devices) return [];
        const named = (name) => (typeof drawn === 'function' && name ? drawn(name) || name : name);
        const put = (a, b, kind, level) => {
            if (!a || !b || a === b) return;
            const key = [a, b].sort().join('\u0000');
            const known = out.get(key);
            if (known) known.level = worse(known.level, level);
            else out.set(key, { a: [a, b].sort()[0], b: [a, b].sort()[1], kind, level });
        };
        idx.devices.forEach((entry) => {
            (entry.mh || []).forEach((segment) => put(named(entry.name), named(segment.peer), 'EVPN-MH', segment.level));
        });
        const carriers = Array.from(idx.devices.values()).filter((entry) => entry.peerlink).map((entry) => named(entry.name));
        carriers.forEach((a, i) => carriers.slice(i + 1).forEach((b) => {
            if (typeof linked === 'function' && linked(a, b)) put(a, b, 'MLAG', 'ok');
        }));
        return Array.from(out.values()).sort((x, y) => (x.a + x.b < y.a + y.b ? -1 : 1));
    };

    // Where a pair's bracket goes: under two devices that stand next to each
    // other on one row. Anything else (another device between them, two rows)
    // gets no bracket rather than one that seems to include its neighbours.
    const bracket = (pos, a, b) => {
        const pa = pos && pos.get(a), pb = pos && pos.get(b);
        if (!pa || !pb || Math.abs(pa.y - pb.y) > 1) return null;
        const left = pa.x <= pb.x ? pa : pb, right = left === pa ? pb : pa;
        let between = false;
        pos.forEach((p) => {
            if (p !== left && p !== right && Math.abs(p.y - left.y) <= 1 && p.x > left.x && p.x < right.x) between = true;
        });
        if (between) return null;
        // From the inner quarter of one box to the inner quarter of the other:
        // the middle of a box is where its links to the row below leave.
        const y = left.y + left.h / 2 + 2, drop = 5;
        const x1 = left.x + left.w / 4, x2 = right.x - right.w / 4;
        const r = (value) => Math.round(value * 10) / 10;
        return {
            d: 'M' + r(x1) + ',' + r(y) + ' v' + drop + ' H' + r(x2) + ' v-' + drop,
            x: r((x1 + x2) / 2), y: r(y + drop),      // the label sits on the line
        };
    };

    // "4 min ago", "2 h 5 min ago"
    const ago = (seconds) => {
        const minutes = Math.floor(Math.max(0, seconds) / 60);
        if (minutes < 1) return 'just now';
        if (minutes < 60) return minutes + ' min ago';
        const hours = Math.floor(minutes / 60);
        if (hours < 48) return hours + ' h ' + (minutes % 60) + ' min ago';
        return Math.floor(hours / 24) + ' days ago';
    };

    return { SOURCES, PAGES, LEVEL_RANK, LEVEL_LABEL, meaningful, index, device, bonds, loopback, pairs, bracket, ago };
});
