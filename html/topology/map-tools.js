/* What the three topology pages share: how old the map is, the list of wiring
 * problems, the list of changes, the search and the link to a view. Pure
 * functions; the few that touch the network or the clipboard get it handed in,
 * so the pages and the tests run the same code.
 */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) module.exports = factory(require('./v2-layout.js'));
    else root.TopologyMapTools = factory(root.TopologyV2Layout);
})(typeof self !== 'undefined' ? self : this, function (L) {
    'use strict';

    const text = (value) => (value == null ? '' : String(value).trim());
    // What the inventory writes for a value it does not have; the serial number
    // of a virtual switch is "Not-Specified".
    const known = (value) => (/^(?:n\/a|na|none|unknown|-|no-info|not[- ]specified)$/i.test(text(value)) ? '' : text(value));
    const plural = (n, one, many) => n + ' ' + (n === 1 ? one : (many || one + 's'));

    // ---------- age ----------
    // The rule of the report pages (css/analysis-guard.js): old is past the
    // limit the last collection run published, plus ten minutes in which a
    // run that is due can still be collecting.
    const LIMIT = 1800, GRACE = 600;
    const pad = (n) => String(n).padStart(2, '0');
    // On the clock of whoever looks: the same moment reads the same on every page.
    const clock = (seconds) => {
        const d = new Date(seconds * 1000);
        return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    };
    const describeAge = (seconds) => {
        if (seconds < 90) return '1 minute';
        if (seconds < 5400) return Math.round(seconds / 60) + ' minutes';
        if (seconds < 172800) return Math.round(seconds / 3600) + ' hours';
        return Math.round(seconds / 86400) + ' days';
    };
    // When the graph was made. A file from before generatedEpoch only has the
    // time it was written, and a restored copy has the time it was restored.
    const writtenAt = (data, modified) => {
        const made = Number(data && data.generatedEpoch);
        if (made > 0) return made;
        const file = modified instanceof Date ? modified.getTime() / 1000 : Date.parse(text(modified)) / 1000;
        return Number.isFinite(file) && file > 0 ? file : 0;
    };
    // The server's clock: a wrong browser clock must not make a map old.
    const serverNow = (response) => {
        const date = Date.parse(response && response.headers ? response.headers.get('Date') || '' : '') / 1000;
        return Number.isFinite(date) && date > 0 ? date : Date.now() / 1000;
    };
    // How long a map stays current, and whether the session still is one:
    // the topology is served without a login, everything beside it is not.
    const collection = async (request) => {
        try {
            const res = await request('/monitor-results/.nfa-current.json');
            if (res.status === 401) return { limit: LIMIT, signedOut: true };
            const limit = res.ok ? Number((await res.json()).max_age_seconds) : NaN;
            return { limit: limit >= 0 ? limit : LIMIT, signedOut: false };
        } catch (error) {
            return { limit: LIMIT, signedOut: false };
        }
    };
    const freshness = ({ written, now, limit } = {}) => {
        if (!(written > 0)) return { known: false, old: false, seconds: 0, text: 'Scan time unknown', title: 'The topology file does not say when it was made.' };
        const seconds = Math.max(0, now - written), old = seconds > (limit >= 0 ? limit : LIMIT) + GRACE;
        return {
            known: true, old, seconds,
            text: (old ? 'Old data · ' + describeAge(seconds) + ' · ' : '') + clock(written),
            title: 'LLDP scan of ' + clock(written) + (old
                ? ', ' + describeAge(seconds) + ' ago. No newer scan has arrived: check the collection before you act on this map.'
                : '.'),
        };
    };

    // ---------- problems ----------
    const STATE = { missing: 'Missing', unexpected: 'Unexpected', nolldp: 'No LLDP', unreachable: 'Unreachable', ok: 'Normal' };
    const endText = (end) => end.device + (end.port ? ' ' + end.port : '');
    // A port that its own switch holds down, and why (generate_topology.py).
    const shutText = (reason) => (!text(reason) ? '' : text(reason) === 'administratively down'
        ? 'administratively down on the switch' : 'shut by the switch: ' + text(reason));
    const downText = (reason) => ' is down' + (text(reason) ? ', ' + shutText(reason) : '');
    // A cable is looked for at the switch: that end is named first.
    const switchFirst = (a, b, endpoint) => (endpoint && endpoint(a.device) && !endpoint(b.device) ? [b, a] : [a, b]);

    // Every cable that needs a pair of hands, one row each, and every device
    // that could not be reached. The rule is Topology 3D's (v3-layout.js):
    // silence toward an endpoint is no problem, many never speak LLDP.
    // `placeOf(name)` gives { rack, unit }, `sinceOf(row)` when it began.
    const problems = (model, { placeOf, sinceOf } = {}) => {
        const place = (name) => (placeOf && placeOf(name)) || {};
        const nodes = model.nodes, byPort = new Map();
        const portKey = (device, port) => device + '\u0000' + port;
        const note = (device, port, cable) => {
            if (!port) return;
            const key = portKey(device, port);
            if (!byPort.has(key)) byPort.set(key, []);
            byPort.get(key).push(cable);
        };
        model.edges.forEach((edge) => edge.cables.forEach((cable) => {
            [[edge.a, edge.b], [edge.b, edge.a]].forEach(([from, to]) => note(from, text((cable.ends[from] || {}).port),
                { state: cable.state, device: to, port: text((cable.ends[to] || {}).port), cable }));
        }));
        const end = (device, info) => {
            const at = place(device);
            return { device, port: text(info && info.port), status: known(info && info.status).toUpperCase(), shut: text(info && info.shut),
                     sees: text(info && info.sees), rack: text(at.rack), unit: text(at.unit), reached: !nodes.get(device).unreachable };
        };
        // What else is known of a port: where the plan sends a cable that is
        // in the wrong place, and what stands where the planned one should.
        const hint = (row, cable) => {
            const out = [];
            [row.a, row.b].forEach((side) => (byPort.get(portKey(side.device, side.port)) || []).forEach((other) => {
                if (other.cable === cable) return;
                const far = endText({ device: other.device, port: other.port });
                if (row.state === 'unexpected' && other.state !== 'unexpected') out.push(endText(side) + ' is planned to ' + far);
                if (row.state === 'missing' && other.state === 'unexpected') out.push(endText(side) + ' is cabled to ' + far);
            }));
            [row.a, row.b].forEach((side) => {
                if (row.state !== 'unexpected' && !side.reached) out.push(side.device + ' was not read in this scan');
                if (row.state === 'missing' && side.reached && side.status === 'DOWN') out.push(endText(side) + downText(side.shut));
                // A device that is not on this map
                if ((row.state === 'missing' || row.state === 'nolldp') && side.sees && !out.some((line) => line.startsWith(endText(side) + ' is cabled to '))) {
                    out.push(endText(side) + ' is cabled to ' + side.sees);
                }
            });
            return out.join('; ');
        };
        const rows = [];
        const put = (state, one, two, cable) => {
            const [a, b] = switchFirst(one, two, (name) => nodes.get(name).endpoint);
            const row = { kind: 'cable', state, label: STATE[state], a, b };
            row.unread = !a.reached || !b.reached;
            row.note = hint(row, cable);
            row.since = sinceOf ? sinceOf(row) || 0 : 0;
            rows.push(row);
        };
        const heard = new Set();        // what the other end of a cable sees there: it runs, whoever cannot log in to it
        model.edges.forEach((edge) => {
            if (edge.cables.some((cable) => cable.state === 'ok')) heard.add(edge.a).add(edge.b);
            const access = nodes.get(edge.a).endpoint || nodes.get(edge.b).endpoint;
            edge.cables.forEach((cable) => {
                if (cable.state === 'ok' || (cable.state === 'nolldp' && access)) return;
                put(cable.state, end(edge.a, cable.ends[edge.a]), end(edge.b, cable.ends[edge.b]), cable);
            });
        });
        nodes.forEach((node) => {
            node.selfLinks.forEach((loop) => {
                if (loop.state === 'ok' || (loop.state === 'nolldp' && node.endpoint)) return;
                put(loop.state, end(node.name, { port: loop.ports[0] }), end(node.name, { port: loop.ports[1] }), null);
            });
            if (!node.unreachable) return;
            const row = { kind: 'device', state: 'unreachable', label: STATE.unreachable, a: end(node.name, null), b: null,
                          unread: true, note: heard.has(node.name) ? 'Not read in the last LLDP scan, but its neighbors see it: check its management port and its login'
                              : 'Not read in the last LLDP scan: check its power, its management port, its login and its LLDP service' };
            row.since = sinceOf ? sinceOf(row) || 0 : 0;
            rows.push(row);
        });
        // Devices first, then what someone can act on, worst first. Cables of
        // a device nobody could read come last: they may be fine.
        const rank = (row) => (row.kind === 'device' ? 0 : row.unread && row.state !== 'unexpected' ? 9
            : { missing: 1, unexpected: 2, nolldp: 3 }[row.state]);
        return rows.sort((x, y) => rank(x) - rank(y) || L.natural(x.a.device, y.a.device) || L.natural(x.a.port, y.a.port)
            || L.natural(x.b ? x.b.device : '', y.b ? y.b.device : ''));
    };
    // What LLDP hears and the map does not draw (not_on_map in topology_edges.py). No problem by
    // itself: a server that is not in the plan stands here as well, so it is counted apart.
    const strangers = (data, { placeOf } = {}) => ((data && Array.isArray(data.notOnMap) && data.notOnMap) || []).map((line) => {
        const [device, port, name, its] = String(line).split('\t'), at = (placeOf && placeOf(device)) || {};
        return { kind: 'stranger', state: 'stranger', label: 'Not on this map', note: 'Neither the plan nor devices.yaml has this name',
            a: { device: text(device), port: text(port), status: '', rack: text(at.rack), unit: text(at.unit) },
            b: { device: text(name), port: text(its), status: '', rack: '', unit: '' } };
    });
    const problemCounts = (rows) => rows.reduce((sum, row) => { sum[row.state] = (sum[row.state] || 0) + 1; return sum; }, {});

    const PROBLEM_COLUMNS = ['Problem', 'Device A', 'Port A', 'Rack A', 'Unit A', 'Port status A',
        'Device B', 'Port B', 'Rack B', 'Unit B', 'Port status B', 'Since', 'Note'];
    const problemTable = (rows) => rows.map((row) => {
        const side = (end) => (end ? [end.device, end.port, end.rack, end.unit, end.status] : ['', '', '', '', '']);
        return [row.label, ...side(row.a), ...side(row.b), row.since ? clock(row.since) : '', row.note];
    });

    // ---------- changes ----------
    // topology.js carries what changed between scans (nfa/topology_changes.py).
    const eventsOf = (data) => (data && data.changes && Array.isArray(data.changes.events) ? data.changes.events : []);
    const eventKey = (event) => (event.device != null ? event.device.toLowerCase()
        : [event.a.toLowerCase() + '\u0000' + event.aPort, event.b.toLowerCase() + '\u0000' + event.bPort].sort().join('\u0001'));
    // What a change means, from what a cable was at the start of the time
    // looked at to what it is at its end.
    const meaning = (event) => {
        const { from, to } = event;
        if (event.device != null) {
            if (from === to) return ['flapped', 'Changed and came back'];
            if (to === 'unreachable') return ['lost', from ? 'Became unreachable' : 'Added, unreachable'];
            if (to === '') return ['removed', 'Device removed'];
            return from === 'unreachable' ? ['returned', 'Reachable again'] : ['added', 'Device added'];
        }
        if (from === to) return ['flapped', 'Changed and came back'];
        if (to === 'missing') return ['lost', from ? 'Went missing' : 'New in the plan, missing'];
        if (to === 'unexpected') return ['unexpected', from === 'ok' ? 'No longer in the plan' : 'New unexpected cable'];
        if (to === '') return ['removed', from === 'unexpected' ? 'Unexpected cable gone' : 'Cable removed'];
        if (from === 'missing') return ['returned', 'Returned'];
        if (from === '') return ['added', 'Cable added'];
        if (from === 'unexpected') return ['added', 'Now in the plan'];
        return to === 'nolldp' ? ['quiet', 'Stopped sending LLDP'] : ['quiet', 'Sends LLDP again'];
    };
    const CHANGE_RANK = { lost: 0, unexpected: 1, returned: 2, added: 3, removed: 4, quiet: 5, flapped: 6 };

    // What changed since `since` (seconds), one row per cable or device with
    // the net effect; without `since`, what the last scan changed. A device
    // that came, went or could not be read brings its cables along: they are
    // counted on its row (`cables`) instead of being listed one by one.
    // `endpoint(name)` says which end of a cable is no switch.
    const changes = (data, { since, endpoint } = {}) => {
        const record = (data && data.changes) || {}, made = Number(data && data.generatedEpoch) || 0;
        const wanted = since == null ? made : since, seen = new Map();
        eventsOf(data).filter((event) => event && event.at >= wanted).sort((x, y) => x.at - y.at).forEach((event) => {
            const key = eventKey(event), first = seen.get(key);
            if (first) Object.assign(first, { to: event.to, at: event.at, times: first.times + (event.n || 1) });
            else seen.set(key, Object.assign({}, event, { times: event.n || 1 }));
        });
        const rows = [], devices = new Map();
        seen.forEach((event) => {
            const [kind, label] = meaning(event);
            const row = { kind, label, at: event.at, from: event.from, to: event.to, times: event.times };
            if (event.device != null) {
                Object.assign(row, { type: 'device', a: { device: event.device, port: '' }, b: null, cables: 0 });
                devices.set(event.device.toLowerCase(), row);
            } else {
                const [a, b] = switchFirst({ device: event.a, port: event.aPort }, { device: event.b, port: event.bPort }, endpoint);
                Object.assign(row, { type: 'cable', a, b });
            }
            rows.push(row);
        });
        const goesWith = (row) => [row.a, row.b].map((end) => devices.get(end.device.toLowerCase())).find((owner) => owner
            && owner.at === row.at && ((owner.kind === row.kind && row.to !== 'unexpected')
                || (owner.kind === 'lost' && row.kind === 'quiet') || (owner.kind === 'returned' && row.kind === 'quiet')));
        const listed = rows.filter((row) => {
            const owner = row.type === 'cable' ? goesWith(row) : null;
            if (owner) owner.cables += 1;
            return !owner;
        });
        listed.sort((x, y) => CHANGE_RANK[x.kind] - CHANGE_RANK[y.kind] || (x.type === 'device' ? 0 : 1) - (y.type === 'device' ? 0 : 1)
            || L.natural(x.a.device, y.a.device) || L.natural(x.a.port, y.a.port));
        const counts = {};
        listed.forEach((row) => { counts[row.kind] = (counts[row.kind] || 0) + 1; });
        return {
            rows: listed, counts, recorded: !!(data && data.changes), since: Number(record.since) || 0,
            previous: Number(record.previous) || 0, complete: Number(record.since) <= wanted || since == null,
            dropped: Number(record.dropped) || 0,
        };
    };
    // Since when a problem has been there: the change that led to it, if the
    // list reaches back that far.
    const sinceIndex = (data) => {
        const last = new Map();
        eventsOf(data).forEach((event) => {
            const key = eventKey(event), known = last.get(key);
            if (!known || known.at < event.at) last.set(key, event);
        });
        return (row) => {
            const event = last.get(eventKey(row.b ? { a: row.a.device, aPort: row.a.port, b: row.b.device, bPort: row.b.port }
                : { device: row.a.device }));
            return event && event.to === row.state ? event.at : 0;
        };
    };
    const CHANGE_COLUMNS = ['Change', 'Device A', 'Port A', 'Device B', 'Port B', 'Seen at', 'Note'];
    const changeNote = (row) => [row.cables ? plural(row.cables, 'cable') + ' with it' : '',
        row.times > 1 ? 'changed ' + row.times + ' times' : ''].filter(Boolean).join('; ');
    const changeTable = (rows) => rows.map((row) => [row.label, row.a.device, row.a.port, row.b ? row.b.device : '',
        row.b ? row.b.port : '', clock(row.at), changeNote(row)]);

    // A file a spreadsheet opens. A name that starts like a formula is written
    // as text: it comes from LLDP, that is, from whatever is plugged in.
    const csv = (columns, rows) => [columns].concat(rows).map((row) => row.map((value) => {
        const cell = String(value == null ? '' : value), safe = /^\s*[=+\-@]/.test(cell) ? "'" + cell : cell;
        return '"' + safe.replace(/"/g, '""') + '"';
    }).join(',')).join('\r\n') + '\r\n';

    // ---------- search ----------
    // Devices whose name, address or serial number holds what was typed.
    // `nodes` are the model's: { name, ip, serial }. Best match first.
    const search = (nodes, query, limit) => {
        const wanted = text(query).toLowerCase(), hits = [];
        if (!wanted) return { total: 0, hits };
        const grade = (value) => (value === wanted ? 0 : value.startsWith(wanted) ? 1 : value.includes(wanted) ? 2 : -1);
        nodes.forEach((node) => {
            const name = grade(node.name.toLowerCase());
            if (name >= 0) { hits.push({ name: node.name, by: 'name', value: node.name, rank: name }); return; }
            const ip = known(node.ip), serial = known(node.serial);
            const address = ip ? grade(ip.toLowerCase()) : -1;
            if (address >= 0 && address < 2 + /[.:]/.test(wanted)) { hits.push({ name: node.name, by: 'ip', value: ip, rank: 3 + address }); return; }
            // Two letters are part of nearly every serial number.
            const number = serial && wanted.length >= 3 ? grade(serial.toLowerCase()) : -1;
            if (number >= 0) hits.push({ name: node.name, by: 'serial', value: serial, rank: 6 + number });
        });
        hits.sort((x, y) => x.rank - y.rank || L.natural(x.name, y.name));
        return { total: hits.length, hits: limit > 0 ? hits.slice(0, limit) : hits };
    };

    // ---------- links to a view ----------
    // The address says what is looked at, so that it can be sent to someone:
    //   ?device=leaf-07               a device, selected
    //   ?device=leaf-07&peer=spine-1  the link between the two
    //   ?device=leaf-07&to=leaf-31    the traced path
    // with fabric=, rail=, health= and problems=1 for the filters.
    const VIEW_KEYS = ['device', 'peer', 'to', 'fabric', 'rail', 'health', 'problems'];
    const readLink = (query) => {
        const given = new URLSearchParams(query || ''), view = {};
        VIEW_KEYS.forEach((key) => {
            const value = text(given.get(key));
            if (value && value.length <= 253) view[key] = value;
        });
        view.problems = view.problems === '1';
        if (!view.device) { delete view.peer; delete view.to; }
        return view;
    };
    // Whatever else the address holds (?demo) stays in it.
    const writeLink = (view, query) => {
        const out = new URLSearchParams(query || '');
        VIEW_KEYS.forEach((key) => {
            const value = key === 'problems' ? (view[key] ? '1' : '') : text(view[key]);
            if (value) out.set(key, value); else out.delete(key);
        });
        const written = out.toString().replace(/=(?=&|$)/g, '');
        return written ? '?' + written : '';
    };
    // The name the map has for a device, whatever case it was asked for in.
    const findDevice = (names, wanted) => {
        const lower = text(wanted).toLowerCase();
        let found = '';
        if (!lower) return found;
        for (const name of names) {
            if (name === text(wanted)) return name;
            if (!found && name.toLowerCase() === lower) found = name;
        }
        return found;
    };

    // NFA is often opened over http, where a browser has no clipboard object.
    const copyText = async (value, doc, nav) => {
        const page = doc || document, clip = (nav || (typeof navigator !== 'undefined' ? navigator : {})).clipboard;
        if (clip && clip.writeText) {
            try { await clip.writeText(value); return true; } catch (error) { /* not allowed here: the older way */ }
        }
        const box = page.createElement('textarea');
        box.value = value;
        box.setAttribute('readonly', '');
        box.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
        page.body.appendChild(box);
        const back = page.activeElement;
        box.select();
        let done = false;
        try { done = page.execCommand('copy'); } catch (error) { done = false; }
        box.remove();
        if (back && back.focus) back.focus();
        return done;
    };

    return { LIMIT, GRACE, STATE, shutText, downText, known, clock, describeAge, writtenAt, serverNow, collection, freshness,
             problems, strangers, problemCounts, PROBLEM_COLUMNS, problemTable, changes, sinceIndex, CHANGE_COLUMNS, changeNote, changeTable, csv,
             search, VIEW_KEYS, readLink, writeLink, findDevice, copyText };
});
