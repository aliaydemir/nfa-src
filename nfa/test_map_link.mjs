// map-link.js: the icon that leads from a device in a table to the map. The
// real script runs against a table made of plain objects; the headings and the
// cells are the ones the pages write.
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const source = read('html/css/map-link.js');

const word = value => ({ nodeType: 3, nodeValue: value, nextSibling: null });
const chain = nodes => { nodes.forEach((node, i) => { node.nextSibling = nodes[i + 1] || null; }); return nodes[0] || null; };
const element = (attributes, ...children) => ({
    nodeType: 1, attributes, firstChild: chain(children.map(child => (typeof child === 'string' ? word(child) : child))),
    children: children.filter(child => typeof child !== 'string'),
    hasAttribute(name) { return name in attributes; },
    getAttribute(name) { return name in attributes ? attributes[name] : null; },
    querySelector() { return this.children.find(child => 'data-p2p-key' in child.attributes || 'data-p2p-orig' in child.attributes) || null; },
});

function page({ role = 'admin', top = '/', menu = null } = {}) {
    const listeners = {}, body = [], head = [];
    const made = tag => ({
        tag, style: {}, events: {}, className: '', hidden: false,
        classList: { names: [], add(name) { this.names.push(name); } },
        setAttribute(name, value) { this[name] = value; },
        addEventListener(name, run) { this.events[name] = run; },
        contains(node) { return node === this; },
    });
    const location = { pathname: '/lldp.html', href: '/lldp.html' };
    const window = { location, addEventListener() {}, top: { location: { pathname: top } } };
    window.parent = menu ? { document: menu } : window;
    vm.runInNewContext(source, {
        window, localStorage: { getItem: name => (name === 'nfa_role' ? role : null) },
        document: {
            addEventListener(name, run) { listeners[name] = run; },
            getElementById: id => head.find(node => node.id === id) || null,
            createElement: made, head: { appendChild: node => head.push(node) }, body: { appendChild: node => body.push(node) },
            createRange: () => ({ selectNodeContents() {}, getBoundingClientRect: () => ({ right: 90 }) }),
        },
    });
    return {
        api: window.NFAMapLink, location, icon: () => body[0], body, head,
        over: cell => listeners.mouseover({ target: cell ? { closest: () => cell } : { closest: () => null } }),
        scroll: () => listeners.scroll(),
    };
}
// A row of a table with these headings; `cells` are texts or elements.
function row(headings, cells) {
    const table = { tHead: { rows: [{ cells: headings.map(text => ({ textContent: text })) }] } };
    const parent = {};
    parent.cells = cells.map((cell, cellIndex) => Object.assign(typeof cell === 'string' ? element({}, cell) : cell, {
        cellIndex, parentElement: parent, closest: name => (name === 'table' ? table : null),
        getBoundingClientRect: () => ({ left: 10, right: 200, top: 40, height: 30 }),
    }));
    return parent.cells;
}
const plain = value => (value === null ? null : { ...value });
const targets = (headings, cells) => { const { api } = page(); return row(headings, cells).map(cell => plain(api.target(cell))); };

test('the device columns of every report lead to the map, the others do not', () => {
    const at = device => ({ device, peer: '' });
    for (const heading of ['Device', 'Device ▲▼', '\n   Local Device ▲ \n', 'Device Name ▲▼', 'Switch', 'Device A', 'Peer Device']) {
        assert.deepEqual(targets([heading, 'Port'], ['leaf-01', 'swp1']), [at('leaf-01'), null], heading);
    }
    for (const heading of ['Devices', 'Peer Z', 'Peer Bond', 'Local Port', 'Local Rack', 'Neighbor Port', 'Hostname', 'Endpoint', 'Value A', 'Expected Port']) {
        assert.deepEqual(targets(['Device', heading], ['leaf-01', 'leaf-02']), [at('leaf-01'), null], heading);
    }
});

test('a neighbor leads to the link of its row', () => {
    const found = targets(['Local Device', 'Local Port', 'Port Status', 'Expected Neighbor', 'Expected Port', 'Active Neighbor'],
        ['leaf-01', 'swp1', 'UP', 'spine-01', 'swp7', 'spine-02']);
    assert.deepEqual(found[0], { device: 'leaf-01', peer: '' });
    assert.deepEqual(found[3], { device: 'leaf-01', peer: 'spine-01' });
    assert.deepEqual(found[5], { device: 'leaf-01', peer: 'spine-02' });
    assert.deepEqual(targets(['Device', 'Neighbor Device'], ['leaf-01', 'spine-01'])[1], { device: 'leaf-01', peer: 'spine-01' });
    assert.deepEqual(targets(['Device A', 'Device B'], ['leaf-01', 'spine-01'])[1], { device: 'leaf-01', peer: 'spine-01' });
    // A cable from a device to itself, and the two halves of a pair, have no link between them to show.
    assert.deepEqual(targets(['Device', 'Neighbor'], ['leaf-01', 'LEAF-01'])[1], { device: 'LEAF-01', peer: '' });
    assert.deepEqual(targets(['Device', 'Peer Device'], ['leaf-01', 'leaf-02'])[1], { device: 'leaf-02', peer: '' });
});

test('the name NFA knows a device by is used, whatever the cell shows', () => {
    const one = cell => targets(['Device'], [cell])[0]?.device;
    assert.equal(one(element({ 'data-p2p-orig': 'leaf-01' }, 'R12-U30')), 'leaf-01');
    assert.equal(one(element({}, element({ 'data-p2p-key': 'leaf-01' }, 'R12-U30'))), 'leaf-01');
    assert.equal(one(element({ 'data-filter': 'leaf-01' }, 'R12-U30')), 'leaf-01');
    assert.equal(one(element({}, '\n   leaf-01 ', element({}, 'reboot'))), 'leaf-01');
    assert.equal(one(element({}, element({}, 'leaf-01'), element({}, '[leaf]'))), 'leaf-01');
});

test('what is no device gets no icon', () => {
    for (const text of ['N/A', 'n/a', '—', '-', '', 'None', 'Unknown', '12', '12 devices', '192.0.2.7', '2001:db8::7', '44:38:39:00:00:01', 'Not discovered']) {
        assert.deepEqual(targets(['Device'], [text]), [null], text);
    }
    // The cell that opens under a row spans the table.
    const { api } = page();
    assert.equal(api.target(row(['Device', 'Port'], ['leaf-01'])[0]), null);
});

test('a BGP neighbor is the host its session is named after, in any VRF', () => {
    const cell = host => element({ 'data-map-device': host }, 'RED / spine-01(swp51) [L2VPN EVPN]');
    assert.deepEqual(targets(['Device', 'Neighbor'], ['leaf-01', cell('spine-01')])[1], { device: 'leaf-01', peer: 'spine-01' });
    // A session with an address only: the analyzer leaves the name empty.
    assert.equal(targets(['Device', 'Neighbor'], ['leaf-01', cell('')])[1], null);
});

test('one icon follows the pointer and leads to the device', () => {
    const p = page();
    const [device, port, neighbor] = row(['Local Device', 'Local Port', 'Active Neighbor'], ['leaf 1'.replace(' ', '(') + ')', 'swp1', 'spine-01']);
    p.over(device);
    assert.equal(p.body.length, 1);
    assert.equal(p.icon().href, '/topology/v3.html?device=leaf(1)');
    assert.equal(p.icon().title, 'Show leaf(1) on the map');
    assert.equal(p.icon()['aria-label'], p.icon().title);
    assert.deepEqual([p.icon().style.left, p.icon().style.top, p.icon().hidden], ['96px', '44px', false]);
    p.over(port);
    assert.equal(p.icon().hidden, true);
    p.over(neighbor);
    assert.equal(p.icon().href, '/topology/v3.html?device=leaf(1)&peer=spine-01');
    assert.equal(p.icon().title, 'Show leaf(1) \u2194 spine-01 on the map');
    p.scroll();
    assert.equal(p.icon().hidden, true);
    p.over(neighbor);
    assert.equal(p.icon().hidden, false);
    assert.deepEqual([p.body.length, p.head.length], [1, 1]);
});

test('Cable Check has no map, and no icon', () => {
    for (const session of [{ role: 'cable' }, { role: 'admin', top: '/cable.html' }]) {
        const p = page(session);
        p.over(row(['Device'], ['leaf-01'])[0]);
        assert.equal(p.api.allowed(), false);
        assert.equal(p.body.length, 0);
    }
    // An operator sees the map; without a login there is no role at all.
    assert.equal(page({ role: 'operator' }).api.allowed(), true);
    assert.equal(page({ role: null }).api.allowed(), true);
});

test('the menu follows to the map, but not when it opens elsewhere', () => {
    const item = () => ({ active: null, classList: { toggle(name, on) { this.owner.active = on; } } });
    const entries = [item(), item()];
    entries.forEach(entry => { entry.classList.owner = entry; });
    const menu = {
        querySelector: name => (name === 'a.menu-item[href="topology/v3.html"]' ? entries[1] : null),
        querySelectorAll: () => entries,
    };
    const p = page({ menu });
    const link = p.api.anchor('leaf-01');
    link.events.click({ button: 0, metaKey: true });
    assert.deepEqual(entries.map(entry => entry.active), [null, null]);
    link.events.click({ button: 0 });
    assert.deepEqual(entries.map(entry => entry.active), [false, true]);
    p.api.open('leaf-01', 'spine-01');
    assert.equal(p.location.href, '/topology/v3.html?device=leaf-01&peer=spine-01');
    // The entry it looks for is the one the shell has.
    assert.ok(read('html/index.html').includes('<a href="topology/v3.html"'));
});

test('every page with a device table loads it, and in one version', () => {
    const files = ['html', 'nfa'].flatMap(dir => readdirSync(new URL('../' + dir, import.meta.url))
        .filter(name => /\.(html|py)$/.test(name) && !name.startsWith('test_')).map(name => dir + '/' + name));
    const versions = new Set(), without = [];
    for (const file of files) {
        const text = read(file), tag = text.match(/<script src="\/css\/map-link\.js\?v=([^"]+)"><\/script>/);
        if (tag) versions.add(tag[1]);
        else if (text.includes('<script src="/css/table-filter.js')) without.push(file);
    }
    assert.deepEqual(without, []);
    assert.equal(versions.size, 1);
    for (const file of ['html/lldp-problem.html', 'html/matrix.html']) assert.match(read(file), /map-link\.js/);
});

test('the raw list of LLDP problems has an icon at every device', () => {
    const text = read('html/lldp-problem.html');
    const start = text.indexOf('function displayLLDPResults('), end = text.indexOf('window.onload', start);
    const added = [];
    const list = { set innerHTML(value) { added.length = 0; }, append: (...nodes) => added.push(...nodes), appendChild: node => added.push(node) };
    const run = api => {
        const context = vm.createContext({ window: { NFAMapLink: api }, NFAMapLink: api,
            document: { getElementById: () => list, createElement: tag => ({ tag }) } });
        vm.runInContext(text.slice(start, end), context);
        context.displayLLDPResults('Created on 2026-01-01 00-00-00\n\n===== leaf-01 =====\n\n-----\nPort  Status\nswp1  Fail  spine-01  swp1  None  None  UP\n');
        return added.filter(node => node && node.device).map(node => node.device);
    };
    assert.deepEqual(run({ allowed: () => true, anchor: device => ({ device }) }), ['leaf-01']);
    assert.deepEqual(run({ allowed: () => false, anchor: device => ({ device }) }), []);
    assert.deepEqual(run(undefined), []);
});

test('a name on the Assets page never leads an operator to a page for admins', () => {
    const text = read('html/assets.html');
    const start = text.indexOf('function assetDeviceHref('), end = text.indexOf('let assetCardHandlersAdded', start);
    const href = role => vm.runInNewContext(text.slice(start, end) + 'assetDeviceHref("leaf 1")', {
        encodeURIComponent, localStorage: { getItem() { if (role === undefined) throw new Error('denied'); return role; } } });
    assert.equal(href('operator'), 'topology/v3.html?device=leaf%201');
    for (const role of ['admin', null, undefined]) assert.equal(href(role), 'device.html?device=leaf%201');
    assert.equal(text.split('assetDeviceHref(deviceName)').length, 2);
});

test('the Topology card of the start page opens the map the links open', () => {
    assert.match(read('html/start.html'), /onclick="window\.location\.href='topology\/v3\.html'"/);
    assert.doesNotMatch(read('html/start.html'), /topology\/main\.html/);
});
