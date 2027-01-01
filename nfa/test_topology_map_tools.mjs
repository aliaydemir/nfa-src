// What the three topology pages share (html/topology/map-tools.js and
// map-lists.js): the age of the map, the list of wiring problems, the list of
// changes, the search and the link to a view.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const V = require('../html/topology/v3-layout.js');
const T = require('../html/topology/map-tools.js');
const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');

const NOW = 1_800_000_000;
const node = (name, icon = 'switch', extra = {}) => ({ name, icon, layerSortPreference: 1, managed: icon === 'switch', matched: true, ...extra });
const cable = (a, aPort, b, bPort, state = 'no', aStatus = 'UP', bStatus = 'UP') => ({
    srcDevice: a, srcIfName: aPort, srcPortStatus: aStatus, tgtDevice: b, tgtIfName: bPort, tgtPortStatus: bStatus, is_missing: state });

// ---------- age ----------
const reply = (status, body, date) => ({ status, ok: status === 200, headers: { get: name => (name === 'Date' ? date || '' : '') },
    json: async () => body });

test('the age follows the rule of the report pages', async () => {
    const age = (minutes, limit) => T.freshness({ written: NOW - minutes * 60, now: NOW, limit });
    assert.equal(age(39).old, false);                    // 30 minutes and ten of grace
    assert.equal(age(41).old, true);
    assert.equal(age(100, 7200).old, false);             // a slower schedule publishes its own limit
    assert.equal(age(131, 7200).old, true);
    assert.match(age(180).text, /^Old data · 3 hours · \d{4}-\d\d-\d\d \d\d:\d\d$/);
    assert.match(age(5).text, /^\d{4}-\d\d-\d\d \d\d:\d\d$/);
    assert.match(age(3 * 1440).title, /3 days ago\. No newer scan has arrived/);
    assert.equal(T.freshness({ written: 0, now: NOW }).known, false);
    assert.equal(T.freshness({ written: NOW + 50, now: NOW }).old, false);
    // Both take the limit and the ten minutes from the same place in the code.
    const guard = read('html/css/analysis-guard.js');
    assert.match(guard, /limit = 1800/);
    assert.match(guard, /age > limit \+ 600/);
    assert.deepEqual([T.LIMIT, T.GRACE], [1800, 600]);

    assert.deepEqual(await T.collection(async () => reply(200, { max_age_seconds: 3600 })), { limit: 3600, signedOut: false });
    assert.deepEqual(await T.collection(async () => reply(401)), { limit: 1800, signedOut: true });
    // No collection yet, a busy backend or no network: the usual limit.
    assert.deepEqual(await T.collection(async () => reply(404)), { limit: 1800, signedOut: false });
    assert.deepEqual(await T.collection(async () => reply(200, {})), { limit: 1800, signedOut: false });
    assert.deepEqual(await T.collection(async () => { throw new Error('offline'); }), { limit: 1800, signedOut: false });
});

test('the time comes from the graph itself, the file is only a fallback', () => {
    const file = new Date(NOW * 1000).toUTCString();
    // A container start restores the file: its date is new, its graph is not.
    assert.equal(T.writtenAt({ generatedEpoch: NOW - 90000 }, file), NOW - 90000);
    assert.equal(T.writtenAt({}, file), NOW);
    assert.equal(T.writtenAt({}, new Date(NOW * 1000)), NOW);
    assert.equal(T.writtenAt({ generatedEpoch: 'soon' }, ''), 0);
    assert.equal(T.serverNow(reply(200, null, file)), NOW);
    assert.ok(Math.abs(T.serverNow(reply(200, null, '')) - Date.now() / 1000) < 5);
});

// ---------- problems ----------
const wrong = () => L.buildModel({
    nodes: [node('leaf-1'), node('leaf-2'), node('leaf-10', 'switch', { unreachable: true }), node('spine-1'), node('spine-2'),
        node('gpu-1', 'server'), node('gpu-2', 'server'), node('=cmd', 'server')],
    links: [
        cable('leaf-1', 'swp1', 'spine-1', 'swp1'),
        cable('leaf-1', 'swp2', 'spine-2', 'swp1', 'yes'),            // its cable goes to spine-1 instead
        cable('leaf-1', 'swp2', 'spine-1', 'swp9', 'fail'),
        cable('leaf-2', 'swp1', 'spine-1', 'swp2', 'no', 'DOWN', 'UP'),
        cable('leaf-2', 'swp2', 'spine-2', 'swp2', 'no_lldp'),
        cable('leaf-10', 'swp1', 'spine-1', 'swp3', 'yes', 'N/A', 'UP'),
        cable('leaf-2', 'swp10', 'gpu-1', 'eth1', 'no_lldp'),          // many servers never speak LLDP
        cable('leaf-2', 'swp11', 'gpu-2', 'eth1', 'yes', 'UP', 'N/A'),
        cable('leaf-2', 'swp12', '=cmd', 'eth1', 'fail'),
        cable('leaf-1', 'swp30', 'leaf-1', 'swp31', 'fail'),
    ],
});

test('the list of problems has one row per cable, worst and actionable first', () => {
    const places = { 'leaf-1': { rack: 'C04', unit: '38' }, 'spine-2': { rack: 'C01', unit: '2' } };
    const rows = T.problems(wrong(), { placeOf: name => places[name], sinceOf: row => (row.a.device === 'leaf-1' ? NOW : 0) });
    assert.deepEqual(rows.map(row => [row.state, [row.a.device, row.a.port].join(' '), row.b ? [row.b.device, row.b.port].join(' ') : '']), [
        ['unreachable', 'leaf-10 ', ''],
        ['missing', 'leaf-1 swp2', 'spine-2 swp1'],
        ['missing', 'leaf-2 swp1', 'spine-1 swp2'],
        ['missing', 'leaf-2 swp11', 'gpu-2 eth1'],                     // the switch first, then the server
        ['unexpected', 'leaf-1 swp2', 'spine-1 swp9'],
        ['unexpected', 'leaf-1 swp30', 'leaf-1 swp31'],
        ['unexpected', 'leaf-2 swp12', '=cmd eth1'],
        ['nolldp', 'leaf-2 swp2', 'spine-2 swp2'],
        ['missing', 'leaf-10 swp1', 'spine-1 swp3'],                   // nobody could look: not a job yet
    ]);
    const at = (state, device) => rows.find(row => row.state === state && row.a.device === device);
    // Where the cable is and where it belongs.
    assert.equal(at('missing', 'leaf-1').note, 'leaf-1 swp2 is cabled to spine-1 swp9');
    assert.equal(at('unexpected', 'leaf-1').note, 'leaf-1 swp2 is planned to spine-2 swp1');
    assert.equal(at('missing', 'leaf-2').note, 'leaf-2 swp1 is down');
    assert.equal(at('missing', 'leaf-10').note, 'leaf-10 was not read in this scan');
    // A switch that its neighbors still see has power, and somebody was sent to look for it
    assert.match(at('unreachable', 'leaf-10').note, /^Not read in the last LLDP scan: check its power, /);
    const seen = L.buildModel({ nodes: [node('leaf-10', 'switch', { unreachable: true }), node('spine-1')],
        links: [cable('leaf-10', 'swp1', 'spine-1', 'swp3', 'no', 'N/A', 'UP')] });
    assert.deepEqual(T.problems(seen).map(row => [row.state, row.note]),
        [['unreachable', 'Not read in the last LLDP scan, but its neighbors see it: check its management port and its login']]);
    assert.deepEqual([at('missing', 'leaf-1').a.rack, at('missing', 'leaf-1').a.unit, at('missing', 'leaf-1').b.rack], ['C04', '38', 'C01']);
    assert.equal(rows.find(row => row.b && row.b.device === 'gpu-2').b.status, '');     // "N/A" is no port status
    assert.deepEqual(T.problemCounts(rows), { unreachable: 1, missing: 4, unexpected: 3, nolldp: 1 });
    assert.deepEqual(T.problems(L.buildModel({ nodes: [], links: [] })), []);
});

test('the list holds what the 3D tour flies to', () => {
    [V.example('small'), V.example('networks')].forEach(data => {
        const model = L.buildModel(data), lay = V.layout(model);
        const listed = new Set(T.problems(model).flatMap(row => (row.b ? [[row.a.device, row.b.device].sort(L.natural).join(' ')] : [row.a.device])));
        const toured = new Set(V.stops(model, lay).flatMap(stop => stop.edges.map(i => lay.edges[i].key.split('\u0000').join(' '))
            .concat(stop.unreachable ? [lay.nodes[stop.i].name] : [])));
        assert.deepEqual([...listed].sort(), [...toured].sort());
    });
});

test('the CSV opens in a spreadsheet and runs nothing there', () => {
    const rows = T.problems(wrong());
    const lines = T.csv(T.PROBLEM_COLUMNS, T.problemTable(rows)).split('\r\n');
    assert.equal(lines.length, rows.length + 2);
    assert.equal(lines[0], T.PROBLEM_COLUMNS.map(name => `"${name}"`).join(','));
    assert.ok(lines.every(line => !line || line.split('","').length === T.PROBLEM_COLUMNS.length));
    assert.ok(lines.some(line => line.includes(`"'=cmd"`)));
    assert.equal(T.csv(['a'], [['x "y"'], [null], ['\t+1']]), '"a"\r\n"x ""y"""\r\n""\r\n"\'\t+1"\r\n');
});

// ---------- changes ----------
const event = (at, a, aPort, b, bPort, from, to, n) => Object.assign({ at, a, aPort, b, bPort, from, to }, n ? { n } : {});
const recorded = (events, extra = {}) => ({ nodes: [], links: [], generatedEpoch: NOW,
    changes: { since: NOW - 86400 * 3, previous: NOW - 900, events, ...extra } });

test('the changes show the net effect in the time looked at', () => {
    const data = recorded([
        event(NOW, 'leaf-1', 'swp1', 'spine-1', 'swp1', 'ok', 'missing'),
        event(NOW, 'leaf-1', 'swp2', 'spine-1', 'swp2', 'missing', 'ok'),
        event(NOW, 'leaf-1', 'swp3', 'spine-1', 'swp3', '', 'unexpected'),
        event(NOW, 'leaf-1', 'swp4', 'spine-1', 'swp4', '', 'ok'),
        event(NOW, 'leaf-1', 'swp5', 'spine-1', 'swp5', 'unexpected', 'ok'),
        event(NOW, 'leaf-1', 'swp6', 'spine-1', 'swp6', 'ok', ''),
        event(NOW - 3600, 'Leaf-1', 'swp2', 'spine-1', 'swp2', 'ok', 'missing', 3),
        event(NOW - 90000, 'leaf-9', 'swp1', 'spine-1', 'swp9', 'nolldp', 'missing'),
    ]);
    const last = T.changes(data);
    assert.deepEqual(last.rows.map(row => [row.a.port, row.label]), [
        ['swp1', 'Went missing'], ['swp3', 'New unexpected cable'], ['swp2', 'Returned'],
        ['swp4', 'Cable added'], ['swp5', 'Now in the plan'], ['swp6', 'Cable removed']]);
    assert.deepEqual(last.counts, { lost: 1, unexpected: 1, returned: 1, added: 2, removed: 1 });
    assert.deepEqual([last.recorded, last.complete, last.previous], [true, true, NOW - 900]);

    // Over a day the cable that went and came back is no loss and no gain.
    const day = T.changes(data, { since: NOW - 86400 });
    const back = day.rows.find(row => row.a.port === 'swp2');
    assert.deepEqual([back.kind, back.label, back.times], ['flapped', 'Changed and came back', 4]);
    assert.equal(T.changeNote(back), 'changed 4 times');
    assert.equal(day.rows.some(row => row.a.device === 'leaf-9'), false);
    assert.equal(day.complete, true);
    const week = T.changes(data, { since: NOW - 7 * 86400 });
    assert.equal(week.rows.some(row => row.a.device === 'leaf-9'), true);
    assert.equal(week.complete, false);                   // the list does not reach back that far
    assert.equal(T.changeTable(last.rows)[0].length, T.CHANGE_COLUMNS.length);
});

test('a device that went or came brings its cables along as one row', () => {
    const cables = (to, from) => [1, 2, 3].map(i => event(NOW, 'gpu-' + i, 'eth1', 'leaf-7', 'swp' + i, from, to));
    const gone = T.changes(recorded([{ at: NOW, device: 'leaf-7', from: 'up', to: 'unreachable' }, ...cables('missing', 'ok'),
        event(NOW, 'gpu-9', 'eth1', 'leaf-8', 'swp1', 'ok', 'missing')]), { endpoint: name => name.startsWith('gpu') });
    assert.deepEqual(gone.rows.map(row => [row.type, row.a.device, row.label, row.cables || 0]), [
        ['device', 'leaf-7', 'Became unreachable', 3], ['cable', 'leaf-8', 'Went missing', 0]]);
    assert.equal(T.changeNote(gone.rows[0]), '3 cables with it');
    const back = T.changes(recorded([{ at: NOW, device: 'leaf-7', from: 'unreachable', to: 'up' }, ...cables('ok', 'missing')]));
    assert.deepEqual(back.rows.map(row => [row.label, row.cables]), [['Reachable again', 3]]);
    // A new device with a cable nobody planned: that one is listed.
    const fresh = T.changes(recorded([{ at: NOW, device: 'leaf-7', from: '', to: 'up' }, ...cables('ok', ''),
        event(NOW, 'leaf-7', 'swp9', 'spine-1', 'swp9', '', 'unexpected')]));
    assert.deepEqual(fresh.rows.map(row => [row.label, row.cables || 0]), [['New unexpected cable', 0], ['Device added', 3]]);
});

test('a map without the list says so instead of "nothing changed"', () => {
    const old = T.changes({ nodes: [], links: [] });
    assert.deepEqual([old.recorded, old.rows.length], [false, 0]);
    assert.deepEqual(T.changes(null).rows, []);
    const first = T.changes(recorded([], { since: NOW, previous: 0 }));
    assert.deepEqual([first.recorded, first.previous, first.rows.length], [true, 0, 0]);
});

test('a problem says since when it has been there, when the list knows', () => {
    const since = T.sinceIndex(recorded([
        event(NOW - 7200, 'spine-2', 'swp1', 'LEAF-1', 'swp2', 'ok', 'missing'),
        event(NOW - 60, 'leaf-2', 'swp1', 'spine-1', 'swp2', 'missing', 'ok'),
        { at: NOW - 900, device: 'leaf-10', from: 'up', to: 'unreachable' }]));
    const rows = T.problems(wrong(), { sinceOf: since });
    const at = (state, device) => rows.find(row => row.state === state && row.a.device === device).since;
    assert.equal(at('missing', 'leaf-1'), NOW - 7200);     // whichever end comes first, whatever the case
    assert.equal(at('unreachable', 'leaf-10'), NOW - 900);
    assert.equal(at('missing', 'leaf-2'), 0);              // the last change says it is fine: no guess
});

// ---------- search ----------
test('a device is found by name, address and serial number', () => {
    const nodes = [
        { name: 'leaf-1', ip: '10.0.0.1', serial: 'MT2301AB01' }, { name: 'leaf-10', ip: '10.0.0.10', serial: 'MT2301AB10' },
        { name: 'spine-1', ip: '192.0.2.7', serial: 'N/A' }, { name: 'gpu-1', ip: 'N/A', serial: undefined }, { name: 'mt23', ip: '', serial: '' },
        { name: 'vx-1', ip: 'No-Info', serial: 'Not-Specified' }];
    const found = (query, limit) => T.search(nodes, query, limit).hits.map(hit => `${hit.name}/${hit.by}`);
    assert.deepEqual(found('LEAF-1'), ['leaf-1/name', 'leaf-10/name']);
    assert.deepEqual(found('10.0.0.1'), ['leaf-1/ip', 'leaf-10/ip']);
    assert.deepEqual(found('.0.2.'), ['spine-1/ip']);
    assert.deepEqual(found('mt23'), ['mt23/name', 'leaf-1/serial', 'leaf-10/serial']);
    assert.deepEqual(found('ab10'), ['leaf-10/serial']);
    assert.deepEqual(found('ab'), []);                      // two letters are in every serial number
    ['n/a', 'spec', 'info'].forEach(query => assert.deepEqual(found(query), [], query));   // no value is not a value
    assert.deepEqual(found('  '), []);
    assert.equal(T.search(nodes, 'leaf', 1).total, 2);
    assert.equal(T.search(nodes, 'leaf', 1).hits.length, 1);
    assert.equal(T.search(new Map(nodes.map(n => [n.name, n])), 'spine').total, 1);     // the model's own map
});

// ---------- links to a view ----------
test('the address holds the view and gives it back', () => {
    const view = { device: 'leaf-07', to: 'gpu 1&2', fabric: 'planes', rail: '3', health: 'lldp', problems: true };
    const query = T.writeLink(view, '');
    assert.equal(query, '?device=leaf-07&to=gpu+1%262&fabric=planes&rail=3&health=lldp&problems=1');
    assert.deepEqual(T.readLink(query), view);
    assert.equal(T.writeLink({}, query), '');
    assert.equal(T.writeLink({ device: 'a' }, '?demo&device=b&peer=c'), '?demo&device=a');
    assert.deepEqual(T.readLink('?peer=x&to=y&problems=yes'), { problems: false });
    assert.deepEqual(T.readLink('?device=' + 'x'.repeat(300)), { problems: false });
    assert.deepEqual(T.readLink(''), { problems: false });
    const names = ['Leaf-1', 'leaf-1', 'spine-1'];
    assert.equal(T.findDevice(names, 'leaf-1'), 'leaf-1');
    assert.equal(T.findDevice(names, 'SPINE-1'), 'spine-1');
    assert.equal(T.findDevice(names, 'spine'), '');
    assert.equal(T.findDevice(names, ''), '');
});

test('a link is copied over http too, where a browser has no clipboard object', async () => {
    const page = (works) => {
        const done = [], box = { style: {}, setAttribute() {}, select() { done.push('select'); }, remove() { done.push('remove'); } };
        return { done, box, createElement: () => box, body: { appendChild() { done.push('append'); } },
                 activeElement: { focus() { done.push('focus'); } }, execCommand: (name) => { done.push(name); return works; } };
    };
    const old = page(true);
    assert.equal(await T.copyText('here', old, {}), true);
    assert.equal(old.box.value, 'here');
    assert.deepEqual(old.done, ['append', 'select', 'copy', 'remove', 'focus']);
    assert.equal(await T.copyText('here', page(false), { clipboard: { writeText: async () => { throw new Error('denied'); } } }), false);
    const modern = page(true), kept = [];
    assert.equal(await T.copyText('here', modern, { clipboard: { writeText: async value => kept.push(value) } }), true);
    assert.deepEqual([kept, modern.done], [['here'], []]);
});

test('names from the data are written as text, never as markup', () => {
    for (const file of ['map-tools.js', 'map-lists.js']) {
        const source = read('html/topology/' + file);
        assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML|document\.write/);
        assert.doesNotMatch(source, /https?:\/\//);
        assert.doesNotMatch(source, /\bfetch\(/);
    }
});
