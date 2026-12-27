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
    const elements = {};
    const one = key => (elements[key] ??= element());
    const context = vm.createContext({
        document: { getElementById: one, querySelector: one, querySelectorAll: () => [], addEventListener() {},
                    visibilityState: 'visible' },
        window: {}, console, setInterval() {}, fetch: async () => ({ ok: false }),
    });
    vm.runInContext(script, context);
    await new Promise(resolve => setTimeout(resolve, 20));   // the first load found no sidecar
    return { context, body: one('#tlt tbody'), button: one('groupToggle') };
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
