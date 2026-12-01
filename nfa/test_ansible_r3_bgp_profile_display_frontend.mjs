import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// BGP Profiles table and View Details panel of the VRF page: both show a
// profile the way the Edit dialog opens it and the role reads it. Ansible
// loads bgp_profiles.yaml as YAML 1.1, where no and off are false; the server
// returns such a value as text, which a plain truth test takes for on. An
// untouched save keeps the value as it is written, so the wrong Yes would
// stay. A peer group without peer_type renders no remote-as and is not shown
// as external.

const page = fs.readFileSync(new URL('../html/vrf-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

class Element {
    constructor() {
        this.value = ''; this.checked = false; this.textContent = ''; this.innerHTML = '';
        this.style = {}; this.children = []; this.classList = { add() {}, remove() {} };
    }
    appendChild(child) { this.children.push(child); }
    querySelectorAll() { return this.children; }
}

// The table row, the View Details panel and the four boxes of the Edit dialog
// of profile P
function show(profile) {
    const elements = new Map();
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        document: { getElementById: element, createElement: () => new Element(), addEventListener() {}, querySelector: () => null },
        fetch: async () => ({ json: async () => ({}) }),
        alert() {},
    });
    vm.runInContext(script, context);
    vm.runInContext(`bgpProfiles = ${JSON.stringify({ P: profile })};`, context);

    context.renderBgpProfilesTable();
    const cells = [...element('bgp-profiles-content').innerHTML.matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map(match => match[1].trim());
    const table = {
        redistribute: cells[1],
        type5: />Yes</.test(cells[2]),
        evpn: />Yes</.test(cells[3]),
    };

    context.viewBgpProfile('P');
    const panel = element('view-bgp-content').innerHTML;
    const line = label => new RegExp(`${label}: <strong>(\\w+)</strong>`).exec(panel)[1] === 'Yes';
    const details = {
        connected: line('Redistribute Connected'),
        static: line('Redistribute Static'),
        type5: line('Export to EVPN Type-5'),
        evpn: /L2VPN EVPN Address Family/.test(panel),
        types: [...panel.matchAll(/<strong style="color: #76b900;">([^<]*)<\/strong>\s*<span class="badge ([\w-]+)">([^<]*)<\/span>/g)]
            .map(match => ({ group: match[1], badge: match[2], text: match[3] })),
    };

    context.openEditBgpProfileModal('P');
    const dialog = {
        connected: element('edit-bgp-redistribute-connected').checked,
        static: element('edit-bgp-redistribute-static').checked,
        type5: element('edit-bgp-export-evpn-type5').checked,
        evpn: element('edit-bgp-enable-evpn').checked,
    };
    return { table, details, dialog };
}

const flags = (connected, isStatic, type5, evpn) => ({
    ipv4_unicast_af: { redistribute_connected_routes: connected, redistribute_static_routes: isStatic, export_to_evpn_type5: type5 },
    l2vpn_evpn_af: { enable_evpn: evpn },
});

test('a no or an off that the server returns as text is shown as off', () => {
    for (const off of ['no', 'off', 'No', 'OFF', 'false', false]) {
        const { table, details, dialog } = show(flags(off, off, off, off));
        assert.deepEqual(table, { redistribute: '-', type5: false, evpn: false }, String(off));
        assert.deepEqual({ ...details, types: undefined },
            { connected: false, static: false, type5: false, evpn: false, types: undefined }, String(off));
        // the same reading as the boxes of the Edit dialog
        assert.deepEqual(dialog, { connected: false, static: false, type5: false, evpn: false }, String(off));
    }
});

test('a yes or an on is shown as on', () => {
    for (const on of ['yes', 'on', 'Yes', 'true', true]) {
        const { table, details, dialog } = show(flags(on, on, on, on));
        assert.deepEqual(table, { redistribute: '✓ Connected, ✓ Static', type5: true, evpn: true }, String(on));
        assert.deepEqual({ ...details, types: undefined },
            { connected: true, static: true, type5: true, evpn: true, types: undefined }, String(on));
        assert.deepEqual(dialog, { connected: true, static: true, type5: true, evpn: true }, String(on));
    }
});

test('each flag is read on its own', () => {
    const { table, details } = show(flags('no', true, 'no', 'yes'));
    assert.deepEqual(table, { redistribute: '✓ Static', type5: false, evpn: true });
    assert.deepEqual({ ...details, types: undefined },
        { connected: false, static: true, type5: false, evpn: true, types: undefined });
});

test('a profile without the address families shows everything off', () => {
    const { table, details } = show({});
    assert.deepEqual(table, { redistribute: '-', type5: false, evpn: false });
    assert.deepEqual(details, { connected: false, static: false, type5: false, evpn: false, types: [] });
});

test('View Details shows the peer type the file has', () => {
    const { details } = show({
        peer_groups: {
            EXT: { peer_type: 'external' },
            INT: { peer_type: 'internal' },
            ASN: { peer_type: 4200100200 },
            NONE: { description: 'no type' },
            NULL: { peer_type: null },
            EMPTY: { peer_type: '' },
            ODD: { peer_type: '"><b>1' },
        },
    });
    assert.deepEqual(details.types, [
        { group: 'EXT', badge: 'badge-orange', text: 'external' },
        { group: 'INT', badge: 'badge-purple', text: 'internal' },
        { group: 'ASN', badge: 'badge-purple', text: '4200100200' },
        // no remote-as is rendered for these: not shown as external
        { group: 'NONE', badge: 'badge-gray', text: '(not set)' },
        { group: 'NULL', badge: 'badge-gray', text: '(not set)' },
        { group: 'EMPTY', badge: 'badge-gray', text: '(not set)' },
        { group: 'ODD', badge: 'badge-purple', text: '&quot;&gt;&lt;b&gt;1' },
    ]);
});
