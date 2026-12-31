import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Timeline page: what many devices report in one collection is one row, and
// what a device reports shortly after its deploy is marked. Run from the
// script of the page in a node vm.

const page = fs.readFileSync(new URL('../html/timeline.html', import.meta.url), 'utf8');
const script = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
    .find(text => text.includes('function groupedItems'));

function element() {
    return {
        style: {}, innerHTML: '', textContent: '', tBodies: [{ rows: [] }], tHead: { rows: [{ cells: [] }] },
        classList: { add() {}, remove() {}, toggle() { return false; }, contains() { return false; } },
        addEventListener() {}, setAttribute() {}, removeAttribute() {}, getAttribute() { return null; },
        querySelectorAll() { return []; }, querySelector() { return element(); }, closest() { return null; },
    };
}

async function load() {
    const elements = {}, listeners = {};
    const one = key => (elements[key] ??= element());
    const context = vm.createContext({ location: { hash: '' },
        document: { getElementById: one, querySelector: one, querySelectorAll: () => [], addEventListener() {},
                    visibilityState: 'visible', documentElement: { dataset: {} }, dispatchEvent() {} }, CustomEvent: class {},
        window: { addEventListener(name, listener) { (listeners[name] ??= []).push(listener); }, NFAAnalysisScope: { selection: async () => ({ scope: null, names: null }) } }, console, setInterval() {}, fetch: async () => ({ ok: false }),
    });
    vm.runInContext(script, context);
    await new Promise(resolve => setTimeout(resolve, 20));   // the first load found no sidecar
    return { context, body: one('#tlt tbody'), button: one('groupToggle'), listeners };
}

const T = 1_800_000_000;
const flap = (device, ts, object = 'swp1', extra = {}) => ({
    ts, severity: 'warning', device, object, kind: 'bgp-session-flap', detail: 'd', domain: 'bgp', ...extra });
const newestFirst = events => events.slice().sort((a, b) => b.ts - a.ts);
// Array.from: the arrays of the page belong to the vm, deepEqual wants those of this module
const kinds = items => Array.from(items, item => item.incident
    ? `${item.incident.devices.length} devices/${item.incident.events.length} events` : item.event.device);

test('events of many devices in one collection are one row', async () => {
    const { context } = await load();
    const events = newestFirst([
        flap('leaf-1', T), flap('leaf-2', T + 2), flap('leaf-2', T + 2, 'swp2'), flap('leaf-3', T + 5),
        flap('spine-1', T + 9), flap('leaf-9', T - 3600),
    ]);
    assert.deepEqual(kinds(context.groupedItems(events)), ['4 devices/5 events', 'leaf-9']);
    const incident = context.groupedItems(events)[0].incident;
    assert.deepEqual(Array.from(incident.devices), ['leaf-1', 'leaf-2', 'leaf-3', 'spine-1']);
    assert.equal(incident.events[0].ts, T + 9);
});

test('two devices, another kind and another collection stay apart', async () => {
    const { context } = await load();
    const drop = (device, ts) => flap(device, ts, 'default', { kind: 'route-drop', domain: 'routes' });
    assert.deepEqual(kinds(context.groupedItems(newestFirst([flap('leaf-1', T), flap('leaf-2', T + 1)]))),
                     ['leaf-2', 'leaf-1']);
    // Three devices, but two kinds: no kind reaches three
    assert.deepEqual(kinds(context.groupedItems(newestFirst([flap('a', T), flap('b', T + 1), drop('c', T + 2)]))),
                     ['c', 'b', 'a']);
    // The same three devices ten minutes later are the next collection
    const twice = newestFirst(['a', 'b', 'c'].flatMap((name, n) => [flap(name, T + n), flap(name, T + 600 + n)]));
    assert.deepEqual(kinds(context.groupedItems(twice)), ['3 devices/3 events', '3 devices/3 events']);
});

test('three parts of the hardware are three faults', async () => {
    // "Hardware problem, 3 devices" was a fan, a full disk and a dead service, and the filter of Detail found none of them
    const { context } = await load();
    const broken = (device, object) => flap(device, T, object, { kind: 'hardware-problem', domain: 'system' });
    assert.deepEqual(kinds(context.groupedItems([broken('a', 'FAN3'), broken('b', '/var'), broken('c', 'nvued')])), ['a', 'b', 'c']);
    const group = context.groupedItems([broken('a', 'PSU2'), broken('b', 'PSU2'), broken('c', 'PSU2'), broken('d', '/var')]);
    assert.deepEqual(kinds(group), ['3 devices/3 events', 'd']);
    // Two such groups on the same switches were two rows that were the same word for word
    assert.match(context.incidentRow(group[0].incident, 0, {}), /<td class='mono'>PSU2<\/td>/);
});

test('an open group and the order of the table outlast the next reading', async () => {
    const { context, body } = await load();
    const count = () => vm.runInContext('incidentsShown.length', context), opened = [];
    const row = index => {
        let open = false;
        return { nextElementSibling: null, getAttribute: () => String(index), classList: { toggle() { open = !open; return open; } },
            insertAdjacentHTML(_where, html) { opened.push([...new Set(html.match(/leaf-\d+/g))].join()); } };
    };
    body.querySelectorAll = what => (what === 'tr.incident' ? Array.from({ length: count() }, (_, index) => row(index)) : []);
    const group = (ts, ...leaves) => leaves.map((leaf, n) => flap(`leaf-${leaf}`, ts + n));
    const old = [...group(T, 1, 2, 3), ...group(T - 3600, 4, 5, 6)];
    context.renderTable(newestFirst(old));
    context.toggleIncident(row(1));
    assert.deepEqual(opened, ['leaf-6,leaf-5,leaf-4']);
    // The next scan brings a group, and one more device to the open one
    context.renderTable(newestFirst([...group(T + 600, 7, 8, 9), ...old, ...group(T - 3590, 10)]));
    assert.deepEqual(opened.slice(1), ['leaf-10,leaf-6,leaf-5,leaf-4']);
    const sorts = [];
    context.sortTable = (...how) => sorts.push(how);
    context.renderTable(newestFirst(old));
    assert.deepEqual(sorts, []);
    vm.runInContext('sorted = {col: 3, numeric: false, asc: false}', context);
    context.renderTable(newestFirst(old));
    assert.deepEqual(sorts, [['tlt', 3, false, false]]);
});

test('an incident stands where its newest event stood', async () => {
    const { context } = await load();
    const other = flap('z', T + 4, 'swp1', { kind: 'link-flap', domain: 'flap' });
    const events = newestFirst([flap('a', T), flap('b', T + 3), flap('c', T + 6), other, flap('old', T - 900)]);
    assert.deepEqual(kinds(context.groupedItems(events)), ['3 devices/3 events', 'z', 'old']);
});

test('a steady stream is cut into incidents of ten minutes at most', async () => {
    const { context } = await load();
    // One event every 60 seconds for 30 minutes, three devices in turn
    const events = newestFirst(Array.from({ length: 31 }, (_, n) => flap('leaf-' + (n % 3), T + 60 * n)));
    const items = context.groupedItems(events);
    assert.ok(items.length >= 3, kinds(items).join());
    for (const item of items.filter(item => item.incident)) {
        const stamps = item.incident.events.map(event => event.ts);
        assert.ok(Math.max(...stamps) - Math.min(...stamps) <= 600);
    }
    assert.equal(items.reduce((sum, item) => sum + (item.incident ? item.incident.events.length : 1), 0), 31);
});

test('a device filter and the Ungrouped switch list every event', async () => {
    const { context, button } = await load();
    const events = newestFirst([flap('a', T), flap('b', T + 1), flap('c', T + 2)]);
    assert.equal(context.groupedItems(events).length, 1);
    context.deviceFilter = 'a';
    assert.equal(context.groupedItems(events).length, 3);
    context.deviceFilter = '';
    context.toggleGrouping();
    assert.equal(button.textContent, 'Ungrouped');
    assert.equal(context.groupedItems(events).length, 3);
    context.toggleGrouping();
    assert.equal(button.textContent, 'Grouped');
    assert.equal(context.groupedItems(events).length, 1);
});

test('the table shows one row for the incident', async () => {
    const { context, body } = await load();
    const events = newestFirst([flap('leaf-1', T), flap('leaf-2', T + 2), flap('leaf-2', T + 2, 'swp2'),
                                flap('leaf-3', T + 5), flap('<b>x</b>', T + 6), flap('leaf-5', T + 7),
                                flap('leaf-9', T - 3600)]);
    context.allEvents = events;
    context.renderTable(events);
    const rows = body.innerHTML.split('</tr>').filter(Boolean);
    assert.equal(rows.length, 2);
    assert.match(rows[0], /^<tr class='incident' data-incident='0' data-devices='&lt;b&gt;x&lt;\/b&gt; leaf-1 leaf-2 leaf-3 leaf-5'>/);
    assert.match(rows[0], /<b>5 devices<\/b>/);
    assert.match(rows[0], /<td class='mono'>6 objects<\/td>/);
    assert.match(rows[0], /BGP session flap/);
    assert.match(rows[0], /6 events on 5 devices in one collection: &lt;b&gt;x&lt;\/b&gt;, leaf-1, leaf-2, leaf-3 and 1 more\. Click to list them\./);
    assert.match(rows[1], /^<tr data-devices='leaf-9'>/);
    assert.equal(context.incidentsShown.length, 1);
});

test('what many switches wrote into their logs stands in the row', async () => {
    const { context, body } = await load();
    const says = (device, second, text) => flap(device, T + second, 'JOURNALCTL_PRIORITY_LOGS', { kind: 'log-error', domain: 'log', detail: text });
    const closed = (device, second) => says(device, second, `2026-12-30T10:28:${10 + second}.123+00:00 ${device} rsyslogd[${900 + second}]: <remote> server seems to have closed connection`);
    const row = events => { context.renderTable(newestFirst(events)); return body.innerHTML; };
    const all = ['leaf-1', 'leaf-2', 'border-1', 'spine-1'].map(closed);
    assert.match(row(all), /4 events on 4 devices in one collection: border-1, leaf-1, leaf-2, spine-1\. <br>rsyslogd\[90\d\]: &lt;remote&gt; server seems to have closed connection<br>Click to list them/);
    // The same from a switch that writes the time in the old way, and another line beside it
    assert.match(row([...all.slice(0, 2), says('leaf-9', 4, 'Dec 30 10:28:14 leaf-9 rsyslogd[7]: <remote> server seems to have closed connection'),
        says('leaf-1', 5, 'Dec 30 10:28:15 leaf-1 kernel: something else')]), /closed connection \(and 1 other line\)<br>/);
    // Nothing that three of them say, and events that are no lines of a log
    assert.doesNotMatch(row(['a', 'b', 'c'].map((device, n) => says(device, n, `Dec 30 10:28:1${n} ${device} app: ${device} says so`))), /<br>/);
    assert.doesNotMatch(row(['a', 'b', 'c'].map((device, n) => flap(device, T + n))), /<br>/);
});

test('what a device reports after its deploy is marked', async () => {
    const { context } = await load();
    const deploy = (device, ts) => ({ ts, severity: 'info', device, object: 'run', kind: 'config-deploy',
                                      detail: 'Fabric Deploy run: config applied', domain: 'system' });
    context.allEvents = newestFirst([deploy('Leaf-1', T), deploy('leaf-2', T + 30)]);
    const times = context.deployTimes();
    assert.equal(context.deployedBefore(flap('leaf-1', T + 300), times), T);
    assert.equal(context.deployedBefore(flap('leaf-1', T + 1200), times), T);
    assert.equal(context.deployedBefore(flap('leaf-1', T + 1201), times), 0);      // too long after
    assert.equal(context.deployedBefore(flap('leaf-1', T - 1), times), 0);         // before the deploy
    assert.equal(context.deployedBefore(flap('leaf-3', T + 300), times), 0);       // another device
    assert.equal(context.deployedBefore(deploy('leaf-1', T + 60), times), 0);      // a deploy is not its own consequence
    assert.match(context.eventRow(flap('leaf-1', T + 300), times, ''), /BGP session flap <span class='badge badge-blue tag-deploy' title='The configuration of this device was deployed at [^']+, within 20 minutes before this'>after deploy<\/span>/);
    assert.doesNotMatch(context.eventRow(flap('leaf-3', T + 300), times, ''), /after deploy/);
    // An incident says how many of its devices were deployed
    const incident = context.groupedItems(newestFirst([flap('leaf-1', T + 300), flap('leaf-2', T + 301), flap('leaf-3', T + 302)]))[0].incident;
    assert.match(context.incidentRow(incident, 0, times), /title='2 of these devices got a new configuration at [^']+, within 20 minutes before this'>after deploy/);
});

test('the deploy of a fabric is one row too, and the page names its kinds', async () => {
    const { context } = await load();
    const events = newestFirst(Array.from({ length: 56 }, (_, n) => ({
        ts: T + 3 * n, severity: 'info', device: 'sw-' + n, object: '20261201-081802', kind: 'config-deploy',
        detail: 'Fabric Deploy 20261201-081802: config applied, confirmed and saved', domain: 'system' })));
    assert.deepEqual(kinds(context.groupedItems(events)), ['56 devices/56 events']);
    assert.equal(context.KIND_LABELS['config-deploy'], 'Config deployed');
    assert.equal(context.KIND_LABELS['config-deploy-failed'], 'Config deploy failed');
    assert.deepEqual([context.KIND_LABELS['routes-back'], context.KIND_LABELS['vrf-back']], ['Routes back', 'VRF back']);
    assert.match(page, /id="groupToggle" onclick="toggleGrouping\(\)"/);
});

test('a bar of the activity chart has the colour of its worst event', async () => {
    const { context } = await load();
    const now = Date.now() / 1000, day = 86400;
    const event = (severity, ago) => flap('leaf-1', now - ago, 'swp1', { severity });
    context.renderActivity([
        event('info', 6 * day),
        event('info', 4 * day), event('warning', 4 * day), event('info', 4 * day),
        event('warning', 2 * day), event('critical', 2 * day), event('warning', 2 * day),
    ]);
    const bars = context.document.getElementById('activitySvg').innerHTML.matchAll(/fill="(#\w+)"/g);
    // green, orange and red as the badges of the events; #333 is a time without any
    assert.deepEqual(Array.from(bars, bar => bar[1]).filter(colour => colour !== '#333'), ['#76b900', '#ff9800', '#f44336']);
});

test('the CSV has the events of a group, and a filter looks at events', async () => {
    const { context } = await load();
    const classes = (...names) => ({ contains: name => names.includes(name) });
    const row = (text, ...names) => ({ style: {}, classList: classes(...names), querySelector: () => null, cells: [{ innerText: text }] });
    const group = row('3 devices', 'incident'), hidden = row('4 devices', 'incident', 'tf-hidden');
    const table = context.document.getElementById('tlt');
    table.tHead = { rows: [{ cells: [{ innerText: 'Device' }] }] };
    table.tBodies = [{ rows: [row('leaf-9'), group, hidden, row('leaf-8', 'tf-hidden')], querySelector: () => null }];
    const toggled = [], body = table.tBodies[0], children = ['leaf-1', 'leaf-2', 'leaf-3'].map(name => row(name, 'incident-child'));
    context.toggleIncident = item => {
        toggled.push(item);
        if (toggled.length === 1) body.rows.splice(2, 0, ...children); else body.rows.splice(2, 3);
    };
    let csv, applied = 0;
    Object.assign(context, { nfaCSV(text) { csv = text; }, URL: { createObjectURL: () => '' } });
    context.window.NFAP2P = { apply() { applied += 1; } };
    Object.assign(context.document, { createElement: () => ({ click() {}, remove() {} }), body: { appendChild() {} } });
    context.downloadCSV();
    assert.equal(csv, '"Device"\n"leaf-9"\n"leaf-1"\n"leaf-2"\n"leaf-3"');
    assert.deepEqual(toggled, [group, group]);
    assert.deepEqual([body.rows.length, applied], [4, 1]);
    // More rows than the page shows: the file says that it was cut
    table.tBodies = [{ rows: [row('leaf-9')], querySelector: () => ({ textContent: 'Showing the newest 2,000 of 2,607 rows' }) }];
    context.downloadCSV();
    assert.equal(csv, '"Device"\n"leaf-9"\n"# Showing the newest 2,000 of 2,607 rows"');
});

test('the filter of a device or an object opens the groups first, with the names the page shows', async () => {
    const { context, listeners } = await load();
    let applied = 0;
    context.window.NFAP2P = { apply() { applied += 1; assert.equal(vm.runInContext('groupIncidents', context), false); } };
    const click = (title, button = true) => {
        const head = { textContent: title + ' \u25b2\u25bc' };
        listeners.click.forEach(listener => listener({ target: { closest: what => (what === 'th' ? head : button ? {} : null) } }));
        return vm.runInContext('groupIncidents', context);
    };
    assert.equal(click('Severity'), true);        // an old critical group stays in the table
    assert.equal(click('Device', false), true);   // the title, not its filter
    assert.equal(applied, 0);
    assert.equal(click('Device'), false);
    assert.equal(applied, 1);
    for (const title of ['Object', 'Detail']) {
        vm.runInContext('groupIncidents = true', context);
        assert.equal(click(title), false);
    }
    applied = 1;
    assert.equal(click('Object'), false);         // open already
    assert.equal(applied, 1);
});

test('a filter for the names of single events does not hide the groups', async () => {
    const { context } = await load();
    const titles = [...page.match(/<table[^>]*id="tlt"[\s\S]*?<\/thead>/)[0].matchAll(/<th>(\w+)<\/th>/g)].map(m => m[1]);
    const cleared = [];
    context.window.TableFilter = { clearAll(table, columns) {
        assert.equal(table, context.document.getElementById('tlt'));
        cleared.push(Array.from(columns, column => titles[column]));
    } };
    context.toggleGrouping();
    context.toggleGrouping();
    assert.deepEqual(cleared, Array(2).fill(['Device', 'Object', 'Detail']));
});
