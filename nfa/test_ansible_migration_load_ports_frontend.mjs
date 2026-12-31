import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-migration.html', import.meta.url), 'utf8');
function fragment(start, end) { return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))); }

// Runs the real loadPorts() and renderPortTable() against canned get-device replies.
function page(replies, extra = {}) {
    const elements = {};
    const $ = id => elements[id] || (elements[id] = {textContent: '', innerHTML: '', value: '', classList: {add() {}, remove() {}, toggle() {}}});
    const alerts = [], overlay = [];
    const context = vm.createContext({
        console, encodeURIComponent, $, alerts,
        fetch: async url => {
            if (url.includes('get-p2p-enrichment')) return {json: async () => ({success: false})};
            const host = decodeURIComponent(url.split('hostname=')[1]);
            return {json: async () => replies[host]};
        },
        showAlert: (message, title) => alerts.push([title, message]), showLoading: on => overlay.push(!!on),
        renderProfileChips() {}, renderFacets() {}, escapeHtml: value => String(value == null ? '' : value),
        ...extra,
    });
    vm.runInContext(`
        let deviceData = {}, portProfiles = {}, vlanProfilesData = {}, portRows = [], activeProfiles = null, mappings = {},
            excludedCount = 0, facetShapes = null, facetRacks = null, facetSUs = null, mode = 'migrate', portFilterRe = null,
            design = null, designName = '';
        const facetRanges = {pmin: '', pmax: '', omin: '', omax: ''};
        const facetExpanded = new Set();
        const selectedDevices = new Set();
        const designRackOf = () => '(none)', designSUOf = () => '(none)';
        function distinctProfiles(rows) { return new Set(rows.map(r => r.profile)); }
        ` + fragment('    async function fetchPool(', '    // ---------- Description tokenizer')
          + fragment('    function peerOf(desc)', '    function rowsOfMode()')
          + fragment('    function rowsOfMode()', '    async function setMode(')
          + fragment('    function rowVisible(r)', '    // ---------- Step 2: mapping')
          + `; globalThis.state = {select: h => selectedDevices.add(h),
                get rows() { return portRows.map(r => r.device + '/' + r.name); },
                get idx() { return portRows.map(r => r.idx); },
                get checked() { return portRows.filter(r => r.checked).map(r => r.device + '/' + r.name); },
                get excluded() { return excludedCount; }};`, context);
    // [{device, port, tick()}] for the rows on screen; tick() runs the row's own onchange handler
    const shown = () => [...$('port-table-body').innerHTML.matchAll(/onchange="([^"]*)"><\/td>\s*<td>([^<]*)<\/td>\s*<td class="mono">([^<\s]*)/g)]
        .map(m => ({device: m[2], port: m[3], tick: () => { context.box = {checked: true}; vm.runInContext(`(function () { ${m[1]} }).call(box)`, context); }}));
    // values built inside the vm belong to another realm: compare plain copies
    const plain = value => JSON.parse(JSON.stringify(value));
    const state = {select: host => context.state.select(host),
        get rows() { return plain(context.state.rows); }, get idx() { return plain(context.state.idx); },
        get checked() { return plain(context.state.checked); },
        get excluded() { return context.state.excluded; }};
    return {context, state, alerts, overlay, shown};
}
const device = config => ({success: true, config, port_profiles: {}, vlan_profiles: {}});
const leaf = peers => device({
    interfaces: {swp7: {description: 'to-spine-01'}, swp8: {description: 'spare'}, swp1: {sw_port_profile: 'ACCESS_A'}},
    bonds: {bond_fw01: {sw_port_profile: 'TRUNK_ALL', bond_members: ['swp3']}},
    vrfs: {default: {bgp: {asn: 65001}}, shared: {bgp: peers === undefined ? {} : {peers}}},
});
const MAPPING = {swp7: {}, '192.0.2.4': {soft_reconfiguration: true, policy: {direction: 'inbound', name: 'rm'}}};

test('explicit BGP peers are read from a list and from a mapping keyed by peer', () => {
    const {context} = page({});
    const names = value => JSON.parse(JSON.stringify(context.bgpPeerNames(value)));
    assert.deepEqual(names(['swp7', '10.0.0.5']), ['swp7', '10.0.0.5']);
    assert.deepEqual(names({swp7: {password: 'x'}, '192.0.2.4': {soft_reconfiguration: true}}), ['swp7', '192.0.2.4']);
    assert.deepEqual(names({swp7: null}), ['swp7']);
    for (const empty of [undefined, null, '', 'swp7', 7, true, [], {}]) assert.deepEqual(names(empty), []);
});

for (const [shape, peers] of [['a list', ['swp7', '192.0.2.4']], ['a mapping', MAPPING]]) {
    test(`Load Ports loads a device whose vrfs.<vrf>.bgp.peers is ${shape}`, async () => {
        const {context, state, alerts, overlay, shown} = page({'border-a': leaf(peers)});
        state.select('border-a');
        await context.loadPorts();
        assert.deepEqual(alerts, []);
        assert.deepEqual(overlay, [true, false]);
        // swp7 is a BGP peer port: excluded. swp8 has no profile: listed for Assign mode.
        assert.deepEqual(state.rows, ['border-a/bond_fw01', 'border-a/swp1', 'border-a/swp8']);
        assert.deepEqual(state.idx, [0, 1, 2]);
        assert.equal(state.excluded, 1);
        assert.deepEqual(shown().map(r => r.port), ['bond_fw01', 'swp1']);
    });
}

test('a device whose host_vars cannot be read is reported and the other devices still load', async () => {
    const odd = device({interfaces: {swp1: {sw_port_profile: 'ACCESS_A'}}, bonds: {bond1: {bond_members: {swp5: {}}}}});
    const {context, state, alerts, overlay, shown} = page({'leaf-a': leaf(undefined), 'leaf-b': odd, 'leaf-c': {success: false, error: 'x'}});
    for (const h of ['leaf-b', 'leaf-c', 'leaf-a']) state.select(h);
    await context.loadPorts();
    assert.deepEqual(overlay, [true, false]);
    assert.equal(alerts.length, 1);
    assert.equal(alerts[0][0], 'Partial Load');
    assert.match(alerts[0][1], /^Failed to load: leaf-b \(unreadable host_vars: .+\), leaf-c \(x\)$/);
    assert.deepEqual(state.rows, ['leaf-a/bond_fw01', 'leaf-a/swp1', 'leaf-a/swp7', 'leaf-a/swp8']);
    const rows = shown();
    assert.deepEqual(rows.map(r => r.device + '/' + r.port), ['leaf-a/bond_fw01', 'leaf-a/swp1']);
    rows[1].tick();
    assert.deepEqual(state.checked, ['leaf-a/swp1']);
});

test('a load that fails leaves the previous port list and its table untouched and says so', async () => {
    const replies = {'leaf-b': leaf(undefined), 'leaf-a': leaf(undefined)};
    const {context, state, alerts, overlay, shown} = page(replies);
    state.select('leaf-b'); state.select('leaf-a');
    await context.loadPorts();
    const before = state.rows;
    const fetchPool = context.fetchPool;
    context.fetchPool = async () => { throw new Error('boom'); };
    await context.loadPorts();          // must not reject
    context.fetchPool = fetchPool;
    assert.deepEqual(alerts, [['Load Failed', 'Load Ports failed: boom. The port list was not changed.']]);
    assert.deepEqual(overlay, [true, false, true, false]);
    assert.deepEqual(state.rows, before);
    const row = shown().find(r => r.device === 'leaf-b' && r.port === 'swp1');
    row.tick();
    assert.deepEqual(state.checked, ['leaf-b/swp1']);
});

test('the table is redrawn in the same step that swaps the port list', async () => {
    let fail = false;
    const {context, state, alerts, shown} = page({'leaf-b': leaf(undefined), 'leaf-a': leaf(undefined)},
        {renderFacets() { if (fail) throw new Error('facets'); }});
    state.select('leaf-b');
    await context.loadPorts();
    state.select('leaf-a'); fail = true;
    await context.loadPorts();          // fails after the swap
    assert.deepEqual(alerts, [['Load Failed', 'Load Ports failed: facets']]);
    for (const row of shown().filter(r => r.device === 'leaf-a')) row.tick();
    assert.deepEqual(state.checked, ['leaf-a/bond_fw01', 'leaf-a/swp1']);
});

test('adding a device with mapping-form peers to a loaded list redraws every row under its own name', async () => {
    const {context, state, alerts, shown} = page({'leaf-b': leaf(undefined), 'leaf-a': leaf(undefined), 'border-a': leaf(MAPPING)});
    state.select('leaf-b'); state.select('leaf-a');   // selection order differs from the sort order
    await context.loadPorts();
    state.select('border-a');
    await context.loadPorts();
    assert.deepEqual(alerts, []);
    const rows = shown();
    assert.deepEqual(rows.map(r => r.device + '/' + r.port), ['border-a/bond_fw01', 'border-a/swp1',
        'leaf-a/bond_fw01', 'leaf-a/swp1', 'leaf-b/bond_fw01', 'leaf-b/swp1']);
    rows.forEach((row, i) => {
        row.tick();
        assert.deepEqual(state.checked, rows.slice(0, i + 1).map(r => r.device + '/' + r.port));
    });
});
