// Shared by the LLDP results and the cabling matrix. Each page owns its
// report, alias maps, active P2P index, rack locations and loading state.
// Keep parsing, P2P port matching and CSV formatting identical on both pages.

function normalizedValue(value) {
    return value === undefined || value === null ? '' : String(value).trim();
}

function isMissingValue(value) {
    const normalized = normalizedValue(value).toLowerCase();
    return normalized === '' || normalized === 'none' || normalized === 'n/a';
}

function displayValue(value) {
    return isMissingValue(value) ? 'N/A' : normalizedValue(value);
}

function sameHostname(left, right) {
    return !isMissingValue(left) && !isMissingValue(right) &&
        deviceNameJs(left) === deviceNameJs(right);
}

// Build case-INSENSITIVE lookup maps. This decouples aliasing from the
// server-side canonical casing (device_names.py rewrites device cells to the
// topology.dot spelling): an alias matches whether the cell shows DC01-... or
// dc01-... The original maps are kept intact for the admin modal.
function rebuildAliasLc() {
    let conflict = false;
    const maps = (source, normalize) => {
        const labels = Object.create(null), owners = Object.create(null);
        for (const [real, value] of Object.entries(source)) {
            const key = normalize(real), label = normalize(value);
            if (!key || !label) continue;
            // Older files may contain both a hostname and its DNS-root
            // spelling. Do not let insertion order choose a winner.
            if (Object.hasOwn(labels, key)) {
                conflict = true;
                labels[key] = null;
            } else labels[key] = value;
            // Shared labels remain available for display, never for matching.
            owners[label] = Object.hasOwn(owners, label) && owners[label] !== key ? null : key;
        }
        for (const label of Object.keys(owners)) {
            if (!labels[owners[label]]) owners[label] = null;
        }
        return [labels, owners];
    };
    [deviceAliasLc, deviceAliasRevLc] = maps(deviceAliasMap, deviceNameJs);
    [portAliasLc, portAliasRevLc] = maps(portAliasMap, writtenPortJs);
    return conflict;
}
function aliasForValue(value, mapLc) {
    if (!mapLc) return undefined;
    const canonical = displayValue(value).toLowerCase();
    const isPort = typeof portAliasLc !== 'undefined' && mapLc === portAliasLc;
    return mapLc[isPort ? writtenPortJs(canonical) : deviceNameJs(canonical)];
}
function aliasedLabel(v, mapLc) {
    const canonical = displayValue(v);
    const alias = aliasForValue(canonical, mapLc);
    return (p2pNamesOn && alias) ? alias : canonical;
}

function determineLLDPStatus(connection) {
    const { lldpStatus, expectedDevice, expectedPort, actualDevice, actualPort, portStatus, localPort } = connection;
    const normalizedLLDPStatus = normalizedValue(lldpStatus).toLowerCase();
    const normalizedPortStatus = normalizedValue(portStatus).toUpperCase();

    // A missing/sentinel local port means the topology row itself is incomplete.
    if (isMissingValue(localPort)) {
        return {
            status: 'FAILED',
            healthClass: 'lldp-critical',
            statusClass: 'status-fail',
            health: 'Local Port Not Defined'
        };
    }

    // Based on actual LLDP status from the data
    if (normalizedLLDPStatus === 'pass') {
        return {
            status: 'SUCCESS',
            healthClass: 'lldp-excellent',
            statusClass: 'status-success',
            health: 'LLDP Connection Verified'
        };
    } else if (normalizedLLDPStatus === 'no-info') {
        // Check if port is physically down
        if (normalizedPortStatus === 'DOWN') {
            return {
                status: 'NO INFO',
                healthClass: 'lldp-unknown',
                statusClass: 'status-no-info',
                health: 'Local Port is DOWN'
            };
        } else {
            return {
                status: 'NO INFO',
                healthClass: 'lldp-unknown',
                statusClass: 'status-no-info',
                health: isMissingValue(portStatus)
                    ? connection.noSuchPort ? 'The switch has no such port' : 'Not read: no answer from the switch or its lldpd, or no such port'
                    : isMissingValue(actualDevice) ? 'No LLDP Response Received'
                    : actualDevice === 'Unknown' ? 'The neighbor sends no name'
                    : 'The neighbor is the right one, its port has no interface name'
            };
        }
    } else if (normalizedLLDPStatus === 'fail') {
        // Check if port is physically down first
        if (normalizedPortStatus === 'DOWN') {
            return {
                status: 'FAILED',
                healthClass: 'lldp-critical',
                statusClass: 'status-fail',
                health: 'Local Port is DOWN'
            };
        }
        if (connection.ambiguity) {
            return {
                status: 'WARNING', healthClass: 'lldp-warning',
                statusClass: 'status-warning', health: connection.ambiguity
            };
        }
        // "None"/"N/A" are absence sentinels, not literal hostnames.
        if (isMissingValue(actualDevice) || isMissingValue(expectedDevice)) {
            return {
                status: 'WARNING',
                healthClass: 'lldp-warning',
                statusClass: 'status-warning',
                health: 'Unexpected Connection'
            };
        }
        // Device identity is case-insensitive; port identifiers remain canonical/exact.
        if (sameHostname(actualDevice, expectedDevice) &&
            !isMissingValue(actualPort) && !isMissingValue(expectedPort) &&
            normalizedValue(actualPort) !== normalizedValue(expectedPort)) {
            return {
                status: 'WARNING',
                healthClass: 'lldp-warning',
                statusClass: 'status-warning',
                health: `Port Mismatch: Expected ${expectedPort}, Got ${actualPort}`
            };
        }
        // Device mismatch (wrong device connected) - also WARNING now
        if (!sameHostname(actualDevice, expectedDevice)) {
            return {
                status: 'WARNING',
                healthClass: 'lldp-warning',
                statusClass: 'status-warning',
                health: `Wrong Device: Expected ${expectedDevice}, Got ${actualDevice}`
            };
        }
        // A raw Fail with matching device/port is still unexpected input.
        return {
            status: 'WARNING',
            healthClass: 'lldp-warning',
            statusClass: 'status-warning',
            health: 'Unexpected Connection'
        };
    } else {
        // Unknown status - treat as warning
        return {
            status: 'WARNING',
            healthClass: 'lldp-warning',
            statusClass: 'status-warning',
            health: `Unknown Status: ${lldpStatus}`
        };
    }
}

// Tolerant device/port matching mirroring ai_p2p._device_keys/_port_aliases:
// FQDN short names and '41/1' <-> 'swp41s0' breakout notations are equivalent.
function deviceKeysJs(name) {
    return indexDeviceKeysJs(p2pIndex, name);
}
function deviceNameJs(name) {
    return normalizedValue(name).toLowerCase().replace(/\.$/, '');
}
function deviceAliasKeys(key, realNames) {
    const label = deviceNameJs(deviceAliasLc[key]);
    const claimed = name => realNames?.has(name) || Object.hasOwn(deviceAliasLc, name);
    const aliases = [];
    if (label && !claimed(label) && deviceAliasRevLc[label] === key) aliases.push(label);
    if (!claimed(key) && deviceAliasRevLc[key]) aliases.push(deviceAliasRevLc[key]);
    return aliases;
}
function indexDeviceKeysJs(map, name) {
    const low = deviceNameJs(name);
    if (!low) return new Set();
    const key = map && map.deviceKey ? map.deviceKey : s => s.split('.')[0];
    const keys = new Set([low]);
    keys.add(key(low));
    // The P2P workbook often labels devices differently from the live
    // hostnames (e.g. oob-leaf-01 vs OOB-01). Display aliases record that
    // mapping, so accept either spelling in both directions.
    Array.from(keys).forEach(k => {
        deviceAliasKeys(k, map?.realNames).forEach(mapped => {
            if (mapped && !keys.has(mapped)) {
                keys.add(mapped);
                keys.add(key(mapped));
            }
        });
    });
    return keys;
}
function cleanPortValue(port) {
    if (port == null) return '';
    const text = String(port).trim();
    if (!text) return '';
    if (/^\d+\.0+$/.test(text)) return text.split('.')[0];
    return text;
}
// Some cabling workbooks write the breakout separator as a hyphen:
// '64-2' is '64/2' and '31-2-1' is '31/2/1'. Only a port made of
// numbers alone is read this way (mirror of ai_p2p._port_text).
function writtenPortJs(port) {
    return cleanPortValue(port).toLowerCase().replace(/\s+/g, '');
}
function portTextJs(port) {
    const p = writtenPortJs(port);
    return /^\d+(?:-\d+){1,2}$/.test(p) ? p.replace(/-/g, '/') : p;
}
function portAliasesJs(port, realPorts) {
    const p = portTextJs(port);
    const aliases = new Set();
    if (!p) return aliases;
    aliases.add(p);
    aliases.add(writtenPortJs(port));
    let m = p.match(/^swp(\d+)s(\d+)$/);
    if (m) {
        aliases.add(m[1] + '/' + (parseInt(m[2], 10) + 1));
        aliases.add(m[1] + '/1/' + (parseInt(m[2], 10) + 1));
    }
    m = p.match(/^swp(\d+)$/);
    if (m) {
        aliases.add(m[1]);
        aliases.add(m[1] + '/1');
        aliases.add(m[1] + '/1/1');
    }
    m = p.match(/^(\d+)\/(\d+)$/);
    if (m) {
        aliases.add('swp' + m[1] + 's' + (parseInt(m[2], 10) - 1));
        if (m[2] === '1') aliases.add('swp' + m[1]);
    }
    // Three-part port/group/sub notation used by some P2P workbooks:
    // '3/1/2' <-> swp3s1. Without group context the breakout mode
    // (2x/4x/8x) is ambiguous, so accept every candidate lane; the
    // design index also carries the group-fitted spelling (see
    // resolvePortMapJs) as the precise key.
    m = p.match(/^(\d+)\/(\d+)\/(\d+)$/);
    if (m) {
        const y = parseInt(m[2], 10), z = parseInt(m[3], 10);
        [y - 1, z - 1, (y - 1) * 2 + (z - 1), (y - 1) * 4 + (z - 1)]
            .forEach(lane => aliases.add('swp' + m[1] + 's' + lane));
        aliases.add(m[1] + '/' + m[3]);
        if (y === 1 && z === 1) aliases.add('swp' + m[1]);
    }
    if (/^\d+$/.test(p)) aliases.add('swp' + p);
    // Display aliases can rename ports too (e.g. enP22p3s0f0np0 -> M1);
    // accept either spelling in both directions, like device names.
    Array.from(aliases).forEach(a => {
        const label = writtenPortJs(portAliasLc[a]);
        const claimed = name => realPorts?.has(name) || Object.hasOwn(portAliasLc, name);
        if (label && !claimed(label) && portAliasRevLc[label] === a) aliases.add(label);
        if (!claimed(a) && portAliasRevLc[a]) aliases.add(portAliasRevLc[a]);
    });
    return aliases;
}
function devicesMatch(a, b) {
    if (isMissingValue(a) || isMissingValue(b)) return false;
    const kb = deviceKeysJs(b);
    for (const k of deviceKeysJs(a)) if (kb.has(k)) return true;
    return false;
}
// A display label such as swp4 may also name a physical interface.
// Reserve observed ports per device before indexing any display aliases.
function reservePortNames(map, connections, modules = []) {
    map.realPorts = new Map();
    const add = (device, port) => {
        if (isMissingValue(device) || isMissingValue(port)) return;
        for (const key of indexDeviceKeysJs(map, device)) {
            if (!map.realPorts.has(key)) map.realPorts.set(key, new Set());
            map.realPorts.get(key).add(writtenPortJs(port));
        }
    };
    for (const conn of connections) {
        add(conn.localDevice, conn.localPort);
        add(conn.actualDevice, conn.actualPort);
    }
    for (const mod of modules) add(mod?.device, mod?.port);
}
function portsMatch(a, b, device) {
    if (isMissingValue(a) || isMissingValue(b)) return false;
    const realPorts = p2pIndex.realPorts?.get(p2pIndex.deviceKey(device));
    const pb = portAliasesJs(b, realPorts);
    for (const p of portAliasesJs(a, realPorts)) if (pb.has(p)) return true;
    return false;
}

function indexByDevicePort(map, device, port, value) {
    const pks = portAliasesJs(port, map.realPorts?.get(map.deviceKey(device)));
    indexDeviceKeysJs(map, device).forEach(dk => pks.forEach(pk => {
        const key = dk + '|' + pk;
        if (!map.has(key)) map.set(key, value);
    }));
}
function lookupByDevicePort(map, device, port) {
    const pks = portAliasesJs(port, map.realPorts?.get(map.deviceKey(device)));
    for (const dk of indexDeviceKeysJs(map, device)) {
        for (const pk of pks) {
            const found = map.get(dk + '|' + pk);
            if (found) return found;
        }
    }
    return null;
}

// Group-fitted OS spelling for three-part 'X/Y/Z' design ports. This is
// the browser mirror of ai_p2p.resolve_port_map (keep both in step; the
// same table of cases runs through both): lane = (Y-1)*W + (Z-1), where
// W (subs per group) is decided per port, so a switch may mix widths:
// the port's own rows when only one breakout fits them ('1/1/1'..'1/2/4'
// can only be 8x: swp1s0..swp1s7), else the live sub-ports of swpX,
// else the widest sub of any three-part port on the device.
const BREAKOUT_STEPS = [1, 2, 4, 8];   // a cage is split 2x, 4x or 8x
function breakoutStepJs(count) {
    for (const step of BREAKOUT_STEPS) if (step >= count) return step;
    return 0;
}
// Device key of the breakout fit, built over the known device names
// (mirror of ai_p2p._breakout_device_key). A name is its lowercase
// spelling. Its first label is usable only for a unique FQDN.
function p2pDeviceKeyFnJs(names, liveNames = []) {
    const live = new Set(liveNames.map(deviceNameJs));
    const claims = new Map();
    [...(names || []), ...live].forEach(name => {
        const low = deviceNameJs(name);
        if (low.indexOf('.') > -1) {
            const short = low.split('.')[0];
            if (!claims.has(short)) claims.set(short, new Set());
            claims.get(short).add(low);
            if (live.has(low) && live.has(short)) claims.get(short).add(short);
        }
    });
    return name => {
        const low = deviceNameJs(name);
        if (low.indexOf('.') === -1) return low;
        const short = low.split('.')[0];
        const owners = claims.get(short);
        return !owners || (owners.size === 1 && owners.has(low)) ? short : low;
    };
}
// livePorts: { device: [interface names] } (or a map keyed by them).
// -> Map(deviceKey -> Map(port number -> highest live sub-port index)),
// -1 = swpX itself is live (unsplit).
function livePortIndexJs(livePorts, deviceKey) {
    const index = new Map();
    if (!livePorts || typeof livePorts !== 'object' || Array.isArray(livePorts)) return index;
    Object.keys(livePorts).forEach(name => {
        const dev = deviceKey(name);
        const ports = livePorts[name];
        if (!dev || !ports || typeof ports !== 'object') return;
        if (!index.has(dev)) index.set(dev, new Map());
        const perPort = index.get(dev);
        (Array.isArray(ports) ? ports : Object.keys(ports)).forEach(port => {
            const m = String(port).trim().toLowerCase().match(/^swp(\d+)(?:s(\d+))?$/);
            if (!m) return;
            const base = parseInt(m[1], 10);
            const sub = m[2] === undefined ? -1 : parseInt(m[2], 10);
            perPort.set(base, Math.max(perPort.has(base) ? perPort.get(base) : -1, sub));
        });
    });
    return index;
}
// ownY / ownZ: highest group and sub the port's own rows use; liveTop:
// highest live sub-port index of swpX (null = none known, -1 = unsplit).
// -> { width: sub-ports per group, guess: nothing proves that width }.
function subsPerGroupJs(ownY, ownZ, liveTop, deviceZ) {
    if (ownY === 1) return { width: ownZ, guess: false };   // lane = Z-1 for any width
    const groups = breakoutStepJs(ownY);
    const fitting = BREAKOUT_STEPS.filter(w => groups && w >= ownZ && groups * w <= 8);
    if (fitting.length === 1) return { width: fitting[0], guess: false };
    // A live swpXsN proves at least N+1 sub-ports. The report rows are a
    // partial inventory, so use the highest index rounded up to a
    // breakout size, never the number of names.
    const total = liveTop !== null && liveTop >= 0 ? breakoutStepJs(liveTop + 1) : 0;
    if (total && groups && total % groups === 0 && total / groups >= ownZ) {
        // The live count settles the width only for the groups the
        // rows show: rows reaching group 2 of a port with 4 or 8
        // sub-ports are two groups of two/four (used here) or the
        // first legs of a design written with one group per leg.
        const others = BREAKOUT_STEPS.filter(more =>
            more > groups && total % more === 0 && total / more >= ownZ);
        return { width: total / groups, guess: others.length > 0 };
    }
    // Borrowed from the widest three-part port of the device.
    return { width: deviceZ, guess: deviceZ !== ownZ };
}
// -> Map('deviceKey|design port' -> OS name). Its .guessed Set holds the
// keys whose name rests on a width nothing proves (rows beyond group 1
// of such a port), as ai_p2p._guessed_ports does.
function resolvePortMapJs(records, livePorts) {
    const groups = new Map();
    const deviceMaxZ = new Map();
    const rows = (records || []).filter(rec => rec && typeof rec === 'object');
    const names = [];
    rows.forEach(rec => names.push(rec.source_name, rec.dest_name));
    const liveNames = livePorts && typeof livePorts === 'object' && !Array.isArray(livePorts)
        ? Object.keys(livePorts) : [];
    const deviceKey = p2pDeviceKeyFnJs(names, liveNames);
    rows.forEach(rec => {
        ['source', 'dest'].forEach(loc => {
            const dev = deviceKey(rec[loc + '_name']);
            const p = portTextJs(rec[loc + '_port']);
            const m = p.match(/^(\d+)\/(\d+)\/(\d+)$/);
            if (!dev || !m) return;
            const x = parseInt(m[1], 10), y = parseInt(m[2], 10), z = parseInt(m[3], 10);
            const key = dev + '|' + x;
            if (!groups.has(key)) groups.set(key, { dev: dev, x: x, entries: [] });
            groups.get(key).entries.push({ y: y, z: z, port: p });
            deviceMaxZ.set(dev, Math.max(deviceMaxZ.get(dev) || 1, z));
        });
    });
    const live = livePortIndexJs(livePorts, deviceKey);
    const resolved = new Map();
    resolved.deviceKey = deviceKey;
    resolved.guessed = new Set();
    groups.forEach(group => {
        const ownY = Math.max.apply(null, group.entries.map(e => e.y));
        const ownZ = Math.max.apply(null, group.entries.map(e => e.z));
        // Unit, slot and port of another make, 1/0/24 and 1/1/48 (ai_p2p._fit_breakout_ports)
        if (Math.max(ownY, ownZ) > 8 || group.entries.some(e => !e.y || !e.z)) return;
        const devLive = live.get(group.dev);
        const liveTop = devLive && devLive.has(group.x) ? devLive.get(group.x) : null;
        const fit = subsPerGroupJs(ownY, ownZ, liveTop, deviceMaxZ.get(group.dev));
        // An unsplit port written X/1/1: the switch has swpX, not swpXs0.
        const whole = liveTop === -1 && ownY === 1 && ownZ === 1;
        group.entries.forEach(e => {
            const key = group.dev + '|' + e.port;
            resolved.set(key, whole ? 'swp' + group.x
                : 'swp' + group.x + 's' + ((e.y - 1) * fit.width + (e.z - 1)));
            if (fit.guess && e.y > 1) resolved.guessed.add(key);
        });
    });
    return resolved;
}
// A missing port on one site cannot fall back to another site's row.
function resolvedKeyJs(map, dev, port) {
    const p = portTextJs(port);
    if (!p) return '';
    const low = deviceNameJs(dev);
    const names = map.deviceKey ? [map.deviceKey(low)] : [low, low.split('.')[0]];
    for (const name of names) {
        if (name && map.has(name + '|' + p)) return name + '|' + p;
    }
    return '';
}
function resolvedOsPortJs(map, dev, port) {
    const key = resolvedKeyJs(map, dev, port);
    return key ? map.get(key) : '';
}
// Live interface inventory for the breakout fit, read from the report
// itself: a row's own port when the switch reports a link state or a
// neighbor on it (an expected-only row can name a port the switch does
// not have), plus the far-end port every discovered neighbor names.
// Keyed by the live name and by what display aliases call the device,
// never by a synthetic short label shared across sites.
function livePortInventoryJs(connections, realNames) {
    const sets = new Map();
    const keyCache = new Map();
    const deviceKey = p2pDeviceKeyFnJs((connections || []).map(c => c.actualDevice),
        (connections || []).map(c => c.localDevice));
    const namesOf = device => {
        const low = deviceNameJs(device);
        const names = new Set([low]);
        // An alias may be recorded under the short name of an FQDN host.
        [low, deviceKey(low)].forEach(key => {
            deviceAliasKeys(key, realNames).forEach(mapped => names.add(mapped));
        });
        return Array.from(names);
    };
    const add = (device, port) => {
        if (isMissingValue(device) || isMissingValue(port)) return;
        if (!keyCache.has(device)) keyCache.set(device, namesOf(device));
        keyCache.get(device).forEach(key => {
            if (!sets.has(key)) sets.set(key, new Set());
            sets.get(key).add(String(port).trim());
        });
    };
    (connections || []).forEach(conn => {
        // Even an unavailable local switch has its own inventory
        // identity. Do not borrow another host's breakout evidence.
        const local = deviceNameJs(conn.localDevice);
        if (local && !sets.has(local)) sets.set(local, new Set());
        const seen = !isMissingValue(conn.actualDevice) && !isMissingValue(conn.actualPort);
        // Port-Status is N/A for a port the switch did not list.
        if (seen || ['UP', 'DOWN', 'UNKNOWN'].includes(conn.portStatus)) {
            add(conn.localDevice, conn.localPort);
        }
        if (seen) add(conn.actualDevice, conn.actualPort);
    });
    const inventory = Object.create(null);
    sets.forEach((ports, key) => { inventory[key] = Array.from(ports); });
    return inventory;
}
function makeP2pEntry(rec, loc, peer, resolvedMap) {
    const dev = rec[loc + '_name'], port = rec[loc + '_port'];
    if (isMissingValue(dev) || isMissingValue(port)) return null;
    const localKey = resolvedKeyJs(resolvedMap, dev, port);
    const peerKey = resolvedKeyJs(resolvedMap, rec[peer + '_name'], rec[peer + '_port']);
    return {
        local_device: dev, local_port: port,
        local_port_os: localKey ? resolvedMap.get(localKey) : '',
        // true: the fitted name rests on a width nothing proves.
        local_port_guess: !!localKey && resolvedMap.guessed.has(localKey),
        local_rack: rec[loc + '_rack'] || '', local_ru: rec[loc + '_ru'] || '',
        local_transceiver: rec[loc + '_transceiver'] || '',
        peer_device: rec[peer + '_name'] || '', peer_port: rec[peer + '_port'] || '',
        peer_port_os: peerKey ? resolvedMap.get(peerKey) : '',
        peer_port_guess: !!peerKey && resolvedMap.guessed.has(peerKey),
        peer_rack: rec[peer + '_rack'] || '', peer_ru: rec[peer + '_ru'] || '',
        peer_transceiver: rec[peer + '_transceiver'] || '',
        seq: rec.seq || '', bundle_id: rec.bundle_id || '',
        compute_tray_id: rec.compute_tray_id, shuffle_box_id: rec.shuffle_box_id,
        cassette_id: rec.cassette_id, shuffle_port: rec.shuffle_port,
        sheet_name: rec.sheet_name || '', row_number: rec.row_number || '',
        cable_type: rec.cable_type || '', cable_length: rec.cable_length || '',
        cable_part: rec.cable_part || '',
        connection_type: rec.connection_type || '', network_type: rec.network_type || '',
        unresolved: !!rec.unresolved
    };
}
// A failed publication can leave a readable older copy. The version store
// is authoritative for both signed-in users and the Cable Check portal.
async function fetchActiveP2pDesign(signal) {
    const options = {cache:'no-store', signal};
    const checked = design => {
        if (design === null || Array.isArray(design) || Array.isArray(design?.connections)) return design;
        // Older static copies may carry only the grouped workbook rows.
        const groups = design?.connections_by_type;
        if (groups && typeof groups === 'object' && !Array.isArray(groups)) {
            const connections = [];
            for (const [kind, rows] of Object.entries(groups)) {
                if (!Array.isArray(rows)) throw new Error('Invalid P2P connection group');
                for (const row of rows) {
                    if (!row || typeof row !== 'object' || Array.isArray(row)) throw new Error('Invalid P2P row');
                    connections.push({...row, connection_type:row.connection_type || kind || 'general'});
                }
            }
            return {...design, connections};
        }
        throw new Error('Invalid P2P design');
    };
    if (globalThis.location?.protocol !== 'file:') {
        const response = await fetch('/inventory-api.sh?action=active-design&kind=p2p', options);
        if (response.ok) {
            const result = await response.json();
            if (result?.success === true) return checked(result.design);
            if (result?.error === 'no active p2p design') return null;
            throw new Error('P2P design unavailable');
        }
        // Only static deployments without a CGI endpoint can rely on
        // the file alone. An access or backend error proves nothing.
        if (![404, 405, 501].includes(response.status)) throw new Error('P2P design unavailable');
    }
    const copy = await fetch('/monitor-results/active-p2p.json', options);
    if (copy.status === 404) return null;
    if (!copy.ok) throw new Error('P2P design unavailable');
    return checked(await copy.json());
}

// A stalled optional lookup must not hold the LLDP report or CSV open.
// The timer covers the response body too, including the static fallback.
async function timedReportLookup(lookup) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 15000);
    try { return await lookup(controller.signal); }
    finally { clearTimeout(timeout); }
}

// One key per written endpoint, like ai_p2p._port_key. Do not turn a
// three-part spelling into a guessed lane when checking for duplicates.
function designEndpointKey(device, port, deviceKey) {
    const text = portTextJs(port);
    const lane = text.match(/^swp(\d+)s(\d+)$/);
    const whole = text.match(/^(?:swp)?(\d+)$/);
    const key = lane ? lane[1] + '/' + (Number(lane[2]) + 1) : whole ? whole[1] + '/1' : text;
    return JSON.stringify([deviceKey(device), key]);
}

function buildP2pIndex(design) {
    p2pDesign = design;
    p2pIndex = new Map();
    const records = design && Array.isArray(design.connections) ? design.connections
        : (Array.isArray(design) ? design : []);
    // Hosts such as GPUs have no local LLDP section. Two distinct planned
    // peers must also remain distinct when only one reports a neighbor.
    const real = p2pIndex.realNames = new Set(), expected = new Set(), planned = new Set();
    for (const conn of allConnections) {
        real.add(deviceNameJs(conn.localDevice));
        if (!isMissingValue(conn.actualDevice)) real.add(deviceNameJs(conn.actualDevice));
        if (!isMissingValue(conn.expectedDevice)) expected.add(deviceNameJs(conn.expectedDevice));
    }
    for (const rec of records) {
        planned.add(deviceNameJs(rec?.source_name));
        planned.add(deviceNameJs(rec?.dest_name));
    }
    for (const [name, label] of Object.entries(deviceAliasLc)) {
        const other = deviceNameJs(label);
        if ((planned.has(name) && planned.has(other)) ||
            (expected.has(name) && expected.has(other))) real.add(other);
    }
    const resolvedMap = resolvePortMapJs(records, livePortInventoryJs(allConnections, p2pIndex.realNames));
    p2pIndex.deviceKey = resolvedMap.deviceKey;
    reservePortNames(p2pIndex, allConnections);
    const entries = [], reservations = [];
    records.forEach(rec => {
        if (rec && typeof rec === 'object') {
            const a = makeP2pEntry(rec, 'source', 'dest', resolvedMap);
            const b = makeP2pEntry(rec, 'dest', 'source', resolvedMap);
            const bucket = rec.unresolved || !a || !b ? reservations : entries;
            if (a) bucket.push(a);
            if (b) bucket.push(b);
        }
    });
    // A port assigned to different peers invalidates both directions of
    // every affected path. Equal copies of the same cable stay usable.
    const assigned = new Map(), conflicts = new Set();
    const endpoint = (e, side) => {
        const fitted = !e[side + '_port_guess'] && e[side + '_port_os'];
        return designEndpointKey(e[side + '_device'], fitted || e[side + '_port'], p2pIndex.deviceKey);
    };
    for (const e of entries) {
        const local = endpoint(e, 'local'), peer = endpoint(e, 'peer');
        if (assigned.has(local) && assigned.get(local) !== peer) conflicts.add(local);
        assigned.set(local, peer);
    }
    if (conflicts.size) {
        for (const e of entries) {
            if (conflicts.has(endpoint(e, 'local')) || conflicts.has(endpoint(e, 'peer'))) e.conflict = true;
        }
    }
    // The first writer of a device|port key wins, in the order of
    // ai_p2p.build_port_index (keep both in step):
    // 1. fitted OS spellings of three-part ports that rest on evidence;
    entries.forEach(e => {
        if (e.local_port_os && !e.local_port_guess) {
            indexByDevicePort(p2pIndex, e.local_device, e.local_port_os, e);
        }
    });
    // 2. design ports that need no fitting, under their tolerant aliases;
    entries.forEach(e => {
        if (!e.local_port_os) indexByDevicePort(p2pIndex, e.local_device, e.local_port, e);
    });
    // 3. fitted spellings that are a guess: they must not take a port
    //    from a row that names it outright;
    entries.forEach(e => {
        if (e.local_port_os && e.local_port_guess) {
            indexByDevicePort(p2pIndex, e.local_device, e.local_port_os, e);
        }
    });
    // 4. the design text of three-part ports: only the exact text when
    //    the spelling is firm (its other candidate lanes are other legs
    //    of the port, so a cable on one of them is not this record),
    //    every tolerant alias when it is a guess.
    entries.forEach(e => {
        if (!e.local_port_os) return;
        if (e.local_port_guess) {
            indexByDevicePort(p2pIndex, e.local_device, e.local_port, e);
            return;
        }
        const exact = portTextJs(e.local_port);
        deviceKeysJs(e.local_device).forEach(dk => {
            if (!p2pIndex.has(dk + '|' + exact)) p2pIndex.set(dk + '|' + exact, e);
        });
    });
    // Keep TBD details available only where no cable owns the port.
    for (const e of reservations) {
        indexByDevicePort(p2pIndex, e.local_device, e.local_port_os || e.local_port, e);
    }
}

function activeP2pDesignFor(conn) {
    if (p2pDesignStatus !== 'ready') return null;
    const entry = lookupByDevicePort(p2pIndex, conn.localDevice, conn.localPort);
    return entry?.conflict ? {conflict:true, unresolved:true} : entry;
}

function validTimestampParts(year, month, day, hour, minute, second) {
    if (year < 1000 || month < 1 || month > 12 || hour > 23 || minute > 59 || second > 59) return false;
    const probe = new Date(Date.UTC(year, month - 1, day, hour, minute, second));
    return probe.getUTCFullYear() === year && probe.getUTCMonth() === month - 1 &&
        probe.getUTCDate() === day && probe.getUTCHours() === hour &&
        probe.getUTCMinutes() === minute && probe.getUTCSeconds() === second;
}

function parseReportTimestamp(value) {
    const input = normalizedValue(value);
    if (!input) return null;

    // Timezone-aware ISO or report-safe form: YYYY-MM-DD HH-MM-SS +0000.
    const aware = input.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2})(?::|-)(\d{2})(?::|-)(\d{2})(?:\.(\d{1,9}))?\s*(Z|[+-]\d{2}:?\d{2})$/i);
    if (aware) {
        const [, yearText, monthText, dayText, hourText, minuteText, secondText, fraction = '', rawOffset] = aware;
        const parts = [yearText, monthText, dayText, hourText, minuteText, secondText].map(Number);
        if (!validTimestampParts(...parts)) return null;
        const offset = rawOffset.toUpperCase() === 'Z' ? 'Z' :
            rawOffset.replace(/^([+-]\d{2})(\d{2})$/, '$1:$2');
        const milliseconds = fraction ? `.${fraction.slice(0, 3).padEnd(3, '0')}` : '';
        const parsed = new Date(`${yearText}-${monthText}-${dayText}T${hourText}:${minuteText}:${secondText}${milliseconds}${offset}`);
        return Number.isNaN(parsed.getTime()) ? null : parsed;
    }

    // Legacy report timestamps have no offset and retain browser-local interpretation.
    const legacy = input.match(/^(\d{4})-(\d{2})-(\d{2}) (\d{2})-(\d{2})(?:-(\d{2}))?$/);
    if (!legacy) return null;
    const [, yearText, monthText, dayText, hourText, minuteText, secondText = '0'] = legacy;
    const [year, month, day, hour, minute, second] =
        [yearText, monthText, dayText, hourText, minuteText, secondText].map(Number);
    if (!validTimestampParts(year, month, day, hour, minute, second)) return null;
    const parsed = new Date(year, month - 1, day, hour, minute, second);
    if (parsed.getFullYear() !== year || parsed.getMonth() !== month - 1 ||
        parsed.getDate() !== day || parsed.getHours() !== hour ||
        parsed.getMinutes() !== minute || parsed.getSeconds() !== second) return null;
    return parsed;
}

function parseLLDPReportData(data) {
    if (typeof data !== 'string') throw new TypeError('LLDP report must be text');
    const lines = data.split(/\r?\n/)
        .map((raw, index) => ({ lineNumber: index + 1, text: raw.trim() }))
        .filter(entry => entry.text !== '');
    if (lines.length === 0) throw new Error('LLDP report is empty');

    const createdPrefix = 'Created on ';
    if (!lines[0].text.startsWith(createdPrefix) ||
        !parseReportTimestamp(lines[0].text.slice(createdPrefix.length))) {
        throw new Error('LLDP report has an invalid Created timestamp');
    }

    if (lines.length > 1 && /^# NFA LLDP scan: [0-9a-f]{32}$/.test(lines[1].text)) {
        lines.splice(1, 1);
    }
    const completeEmpty = lines[lines.length - 1].text === '# NFA LLDP complete: 0 rows';
    if (completeEmpty) lines.pop();
    let hasColumns = false;
    const connections = [];
    let currentDevice = '';

    lines.slice(1).forEach(({ lineNumber, text: line }) => {
        const deviceMatch = line.match(/^=+\s+(\S+)\s+=+$/);
        if (deviceMatch) {
            currentDevice = deviceMatch[1];
            hasColumns = false;
            return;
        }
        if (/^-{3,}$/.test(line)) return;

        const parts = line.split(/\s+/);
        const isColumnHeader = parts.length === 7 &&
            parts.join('|') === 'Port|Status|Exp-Nbr|Exp-Nbr-Port|Act-Nbr|Act-Nbr-Port|Port-Status';
        if (isColumnHeader) {
            hasColumns = true;
            if (!currentDevice) throw new Error(`Line ${lineNumber}: column header before device`);
            return;
        }
        if (!currentDevice) throw new Error(`Line ${lineNumber}: data before device header`);
        if (parts.length !== 7) {
            throw new Error(`Line ${lineNumber}: expected 7 LLDP columns, got ${parts.length}`);
        }

        const [localPort, status, expectedDevice, expectedPort,
            rawActualDevice, rawActualPort, rawPortStatus] = parts;
        if (!['Pass', 'Fail', 'No-Info'].includes(status)) {
            throw new Error(`Line ${lineNumber}: unsupported LLDP status ${status}`);
        }
        const portStatus = rawPortStatus.toUpperCase();
        if (!['UP', 'DOWN', 'UNKNOWN', 'N/A'].includes(portStatus)) {
            throw new Error(`Line ${lineNumber}: unsupported port status ${rawPortStatus}`);
        }
        let ambiguity = '';
        if (status === 'Fail' && rawActualDevice === 'Ambiguous') {
            const match = rawActualPort.match(/^(local|remote)=(.*)$/);
            if (match || rawActualPort === 'None') {
                ambiguity = 'Ambiguous LLDP neighbors on ' + (match ? match[1] : 'local') + ' port';
                if (match && match[2]) ambiguity += ': ' + match[2].split(',').join(', ');
            }
        }
        connections.push({
            ambiguity,
            localDevice: currentDevice,
            localPort,
            expectedDevice,
            expectedPort,
            actualDevice: ambiguity || isMissingValue(rawActualDevice) ? null : rawActualDevice,
            actualPort: ambiguity || isMissingValue(rawActualPort) ? null : rawActualPort,
            lldpStatus: status,
            portStatus,
            originalLine: line
        });
    });

    if (completeEmpty && (connections.length || !hasColumns)) throw new Error('Invalid LLDP empty report marker');
    if (!connections.length && !completeEmpty) throw new Error('LLDP report contains no port rows');
    // swp49s0 in the plan and swp49 on the switch: one that told the state of other ports has no such port
    const answered = new Set(connections.filter(c => c.portStatus !== 'N/A').map(c => c.localDevice));
    connections.forEach(c => { if (c.portStatus === 'N/A' && answered.has(c.localDevice)) c.noSuchPort = true; });
    return connections;
}

// Both workbook locations and the simple Rack / Unit import are
// resolved by the same backend helper used by the headless CSV export.
// Only canonical hostnames are keys; display labels never identify a rack.
function connectionLocationValues(connection) {
    return [connection.localDevice, connection.expectedDevice, connection.actualDevice]
        .flatMap(hostname => {
            const key = String(hostname == null ? '' : hostname).trim().toLowerCase().replace(/\.$/, '');
            const location = deviceLocations && Object.hasOwn(deviceLocations, key) ? deviceLocations[key] : null;
            return location ? [location.rack || '', location.unit || ''] : ['', ''];
        });
}

// The words for it, as lldp_export.py has them
function shutText(why) {
    return !why ? '' : why === 'administratively down' ? 'administratively down on the switch' : 'shut by the switch: ' + why;
}

// Why the switch itself holds a port down (BPDU guard, link flap protection ...), or that somebody has shut it there
function shutBySwitch(connection) {
    const ports = shutPorts[String(connection.localDevice).toLowerCase().replace(/\.$/, '')];
    return connection.portStatus === 'DOWN' && ports ? ports[connection.localPort] || '' : '';
}

// CSV Download Function
const CSV_HEADERS = Object.freeze([
    'Local Device', 'Local Rack', 'Local U-Pos', 'Local Port', 'Port Status',
    'Expected Neighbor', 'Expected Rack', 'Expected U-Pos', 'Expected Port',
    'Active Neighbor', 'Active Rack', 'Active U-Pos', 'Active Port',
    'Status', 'Connection Health', 'P2P Sheet', 'P2P Line', 'P2P SEQ'
]);

function spreadsheetSafeValue(value, blankMissing = false) {
    const text = blankMissing
        ? String(value == null ? '' : value).trim()
        : displayValue(value);
    return /^\s*[=+\-@]/.test(text) ? `'${text}` : text;
}

function csvField(value, blankMissing = false) {
    const text = spreadsheetSafeValue(value, blankMissing);
    return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

// The file has to say what the operator is reading on screen, so the six
// device/port columns carry whatever setAliasedCell put in those very
// cells (lldp_export.ALIASED_CSV_COLUMNS pins the same indices for the
// headless ?p2p=1 export). The design join below stays on the report's
// own names — a label must not move a P2P metadata row.
function canonicalConnectionRow(connection) {
    const status = determineLLDPStatus(connection);
    const design = activeP2pDesignFor(connection);
    const locations = connectionLocationValues(connection);
    const shut = shutBySwitch(connection);      // a new cable does not help there
    const row = [
        aliasedLabel(connection.localDevice, deviceAliasLc),
        locations[0],
        locations[1],
        aliasedLabel(connection.localPort, portAliasLc),
        displayValue(connection.portStatus),
        aliasedLabel(connection.expectedDevice, deviceAliasLc),
        locations[2],
        locations[3],
        aliasedLabel(connection.expectedPort, portAliasLc),
        aliasedLabel(connection.actualDevice, deviceAliasLc),
        locations[4],
        locations[5],
        aliasedLabel(connection.actualPort, portAliasLc),
        displayValue(status.status),
        displayValue(status.health) + (shut && ', ' + shutText(shut))
    ];
    return row.concat(design ? [
        design.sheet_name == null ? '' : design.sheet_name,
        design.row_number == null ? '' : design.row_number,
        design.seq == null ? '' : design.seq
    ] : ['', '', '']);
}

function buildLLDPCSV(connections) {
    const lines = [CSV_HEADERS.map(value => csvField(value)).join(',')];
    const optionalColumns = new Set([1, 2, 6, 7, 10, 11, 15, 16, 17]);
    connections.forEach(connection => {
        lines.push(canonicalConnectionRow(connection)
            .map((value, index) => csvField(value, optionalColumns.has(index)))
            .join(','));
    });
    return lines.join('\r\n') + '\r\n';
}

// Keep the handoff in the current tab and use only canonical identities.
// A direct URL or a later session starts with a clean view.
function takeWiringSelection(to) {
    try {
        const key = 'nfa.wiring.' + to;
        const item = JSON.parse(sessionStorage.getItem(key) || 'null');
        sessionStorage.removeItem(key);
        if (!item || !Number.isFinite(item.expires) || item.expires < Date.now() ||
            !Array.isArray(item.devices) || !item.devices.every(x=>typeof x==='string') ||
            (item.focus && !(Array.isArray(item.focus) && item.focus.length===2 && item.focus.every(x=>typeof x==='string')))) return null;
        return item;
    } catch (_) { return null; }
}
function openWiringPage(to, selection) {
    const file = to === 'matrix' ? 'matrix.html' : 'lldp.html';
    try {
        sessionStorage.setItem('nfa.wiring.'+to, JSON.stringify({...selection,expires:Date.now()+60000}));
        if (parent !== window) {
            if (parent.location.pathname === '/cable.html') {
                parent.location.hash = to === 'matrix' ? 'matrix' : 'cable';
                return;
            }
            const item = parent.document.querySelector('a.menu-item[href="'+file+'"]');
            if (item) { item.click(); return; }
        }
    } catch (_) { /* storage or the embedding page may be unavailable */ }
    location.href = '/'+file;
}
