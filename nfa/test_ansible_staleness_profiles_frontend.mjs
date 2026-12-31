import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Edit VLAN (VLAN Report and Fabric Config), Edit Port Profile and Edit BGP
// Profile: a save posts the revision of the profile file the form was filled
// from, not the one the page read later. When the backend refuses the save as
// a conflict the form stays open with its entries, the page says that nothing
// was saved, and the form is refused again until it is reopened.

const pages = {};
function pageOf(name) {
    if (!pages[name]) {
        const html = fs.readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
        const attr = (attrs, key) => new RegExp(`\\b${key}="([^"]*)"`).exec(attrs)?.[1];
        // Form controls as the page markup declares them: kind and, for a select, its static options
        const controls = {};
        for (const [, attrs] of html.matchAll(/<input\b([^>]*)>/g)) {
            if (attr(attrs, 'id')) controls[attr(attrs, 'id')] = { kind: attr(attrs, 'type') || 'text' };
        }
        for (const [, attrs, markup] of html.matchAll(/<select\b([^>]*)>([\s\S]*?)<\/select>/g)) {
            controls[attr(attrs, 'id')] = { kind: /\bmultiple\b/.test(attrs) ? 'multi-select' : 'select', markup };
        }
        pages[name] = { script: html.match(/<script>([\s\S]*?)<\/script>/)[1], controls };
    }
    return pages[name];
}

const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, '&');

class Element {
    constructor({ kind = 'text', markup = '' } = {}) {
        this.kind = kind; this.options = []; this.style = {}; this.dataset = {}; this.textContent = '';
        this.disabled = false; this.html = ''; this.text = ''; this.on = false; this.children = [];
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c),
            toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)) };
        if (markup) this.innerHTML = markup;
    }
    get isSelect() { return this.kind.endsWith('select'); }
    get checked() { return this.on; }
    set checked(state) { this.on = Boolean(state); }
    get innerHTML() { return this.html; }
    set innerHTML(html) {
        this.html = String(html);
        if (!this.isSelect) return;
        this.options = [...this.html.matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)/g)]
            .map(([, value, attrs, text]) => ({ value: decode(value), textContent: decode(text),
                selected: /\sselected\b/.test(attrs), dataset: {} }));
        // Like a browser, a single select shows its first option unless one is marked selected
        if (this.kind === 'select' && this.options.length && !this.options.some(o => o.selected)) this.options[0].selected = true;
    }
    get value() { return this.isSelect ? (this.options.find(o => o.selected)?.value ?? '') : this.text; }
    set value(value) {
        const text = value === null || value === undefined ? '' : String(value);
        if (this.isSelect) {
            let found = false;
            for (const option of this.options) { option.selected = !found && option.value === text; found ||= option.selected; }
        } else {
            this.text = text;
        }
    }
    get selectedOptions() { return this.options.filter(o => o.selected); }
    appendChild(child) { this.children.push(child); if (this.isSelect) this.options.push(child); }
    querySelector() { return null; }
    querySelectorAll() { return []; }
    setAttribute() {}
    addEventListener() {}
    reset() {}
    focus() {}
}

// replies: action -> reply object or function(call)
function open(name, replies) {
    const { script, controls } = pageOf(name);
    const elements = new Map(), calls = [], alerts = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element(controls[id]));
        return elements.get(id);
    };
    const context = vm.createContext({
        console: { error() {}, log() {} },
        URLSearchParams, setTimeout: () => 0,
        window: { location: { search: '' } },
        alert: text => alerts.push(String(text)),
        // init() stops at the auth check, the pages are driven directly
        NFAAuth: { check: async () => false, isAdmin: () => true },
        document: { getElementById: element, createElement: () => new Element(), addEventListener() {},
            querySelectorAll: () => [], querySelector: () => null, body: new Element() },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            const reply = typeof replies[call.action] === 'function' ? replies[call.action](call) : replies[call.action];
            if (reply === undefined) throw new Error('Unexpected action: ' + call.action);
            return { ok: true, status: 200, json: async () => reply };
        },
    });
    vm.runInContext(script, context);
    return {
        context, element, alerts, calls,
        visible: id => element(id).classList.contains('visible'),
        count: action => calls.filter(c => c.action === action).length,
        posts: action => calls.filter(c => c.action === action).map(c => c.body),
        revisions: action => calls.filter(c => c.action === action).map(c => c.body.expected_revision),
    };
}

const conflict = file => ({ success: false, conflict: true, current_revision: 'x',
    error: file + ' was changed on the server after this page loaded it. Nothing was saved. ' +
        'Reload to see the current values, then repeat your change.' });
const HINT = 'Your entries are still in the form. Close it and open it again to load the current values.';

const VLAN_A = { description: 'old', l2vni: 100100, vrf: 'blue', vrr_vip: '192.0.2.254/24',
    even_ip: '192.0.2.252/24', odd_ip: '192.0.2.253/24', vrr_vmac: '44:38:39:ff:00:64' };

// ---------------------------------------------------------------------------
// VLAN Report: Edit VLAN and Edit Port Profile
// ---------------------------------------------------------------------------

// state: the revisions the readers return at the moment, and the answers of the two writers
function vlanReport(state) {
    return open('vlan-report.html', {
        'get-vlan-report': () => ({ success: true, vlan_profiles: { VLAN_A: { vrr: { state: true }, vlans: { 100: VLAN_A } } },
            vlan_device_map: { VLAN_A: [] }, host_vlans: [], device_count: 0, vrf_count: 1,
            ...(state.vlan === undefined ? {} : { vlan_profiles_revision: state.vlan }) }),
        'get-port-profiles': () => ({ success: true,
            port_profiles: { ACCESS_100: { description: 'servers', sw_port_mode: 'access', access_vlan: 100 } },
            ...(state.port === undefined ? {} : { port_profiles_revision: state.port }) }),
        'get-all-leaked-subnets': { success: true, leaked_subnets: {} },
        'get-vrfs': { success: true, vrfs: ['default', 'blue'] },
        'get-leaking-targets': { success: true, targets: [] },
        'update-vlan': () => state.vlanAnswer,
        'update-port-profile': () => state.portAnswer,
    });
}

test('Edit VLAN posts the revision of the file the form was filled from', async () => {
    const state = { vlan: 'r1', port: 'p1', vlanAnswer: { success: true, profile_name: 'VLAN_A', renamed: false, updated_hosts: [] } };
    const p = vlanReport(state);
    await p.context.loadData();
    await p.context.editVlan('VLAN_A');
    // The file changes and the page reads it again behind the open form
    state.vlan = 'r2';
    await p.context.loadData();
    await p.context.saveVlanEdit();
    assert.deepEqual(p.revisions('update-vlan'), ['r1']);
    assert.equal(p.posts('update-vlan')[0].original_name, 'VLAN_A');
    assert.equal(p.visible('edit-modal'), false);
    assert.match(p.alerts.at(-1), /^VLAN updated successfully!/);
});

test('a refused Edit VLAN save keeps the form and its entries and reports no success', async () => {
    const state = { vlan: 'r1', port: 'p1', vlanAnswer: conflict('vlan_profiles.yaml') };
    const p = vlanReport(state);
    await p.context.loadData();
    await p.context.editVlan('VLAN_A');
    p.element('edit-vlan-vrr-vmac').value = '44:38:39:ff:0b:0b';
    const reads = p.count('get-vlan-report');
    state.vlan = 'r2';
    await p.context.saveVlanEdit();
    assert.deepEqual(p.alerts, [conflict('vlan_profiles.yaml').error + '\n\n' + HINT]);
    assert.equal(p.visible('edit-modal'), true);
    assert.equal(p.element('edit-vlan-vrr-vmac').value, '44:38:39:ff:0b:0b');
    assert.equal(p.posts('update-vlan')[0].vrr_vmac, '44:38:39:ff:0b:0b');
    assert.equal(p.count('get-vlan-report'), reads + 1);   // the table behind the form is current
    assert.equal(p.count('add-subnet-leak'), 0);
    assert.equal(p.element('btn-save-edit').disabled, false);
    // The open form keeps its revision, so Save is refused again
    await p.context.saveVlanEdit();
    assert.deepEqual(p.revisions('update-vlan'), ['r1', 'r1']);
    // Reopened, it is filled from the current file and posts that revision
    p.context.closeEditModal();
    await p.context.editVlan('VLAN_A');
    await p.context.saveVlanEdit();
    assert.deepEqual(p.revisions('update-vlan'), ['r1', 'r1', 'r2']);
});

test('Edit Port Profile posts its own revision and a refused save keeps the form', async () => {
    const state = { vlan: 'r1', port: 'p1', portAnswer: conflict('sw_port_profiles.yaml') };
    const p = vlanReport(state);
    await p.context.loadData();
    p.context.openEditPortProfileModal('ACCESS_100');
    p.element('edit-pp-description').value = 'servers (rack 7)';
    const reads = p.count('get-port-profiles');
    state.port = 'p2';
    await p.context.savePortProfile();
    // The profile has no stp_* key and no STP box was touched: none is posted
    assert.deepEqual(p.posts('update-port-profile'), [{ original_name: 'ACCESS_100', profile_name: 'ACCESS_100',
        description: 'servers (rack 7)', sw_port_mode: 'access', access_vlan: 100, expected_revision: 'p1' }]);
    assert.deepEqual(p.alerts, [conflict('sw_port_profiles.yaml').error + '\n\n' + HINT]);
    assert.equal(p.visible('edit-port-profile-modal'), true);
    assert.equal(p.element('edit-pp-description').value, 'servers (rack 7)');
    assert.equal(p.count('get-port-profiles'), reads + 1);
    assert.equal(p.element('btn-save-pp').disabled, false);
    await p.context.savePortProfile();
    p.context.closeEditPortProfileModal();
    p.context.openEditPortProfileModal('ACCESS_100');
    await p.context.savePortProfile();
    assert.deepEqual(p.revisions('update-port-profile'), ['p1', 'p1', 'p2']);
});

test('VLAN Report sends no revision when the backend returned none', async () => {
    const state = { vlanAnswer: { success: true, profile_name: 'VLAN_A' }, portAnswer: { success: true } };
    const p = vlanReport(state);
    await p.context.loadData();
    await p.context.editVlan('VLAN_A');
    await p.context.saveVlanEdit();
    p.context.openEditPortProfileModal('ACCESS_100');
    await p.context.savePortProfile();
    assert.equal('expected_revision' in p.posts('update-vlan')[0], false);
    assert.equal('expected_revision' in p.posts('update-port-profile')[0], false);
});

test('another error of an Edit VLAN save is shown as before', async () => {
    const state = { vlan: 'r1', port: 'p1', vlanAnswer: { success: false, error: 'Invalid VRR VIP: x' } };
    const p = vlanReport(state);
    await p.context.loadData();
    await p.context.editVlan('VLAN_A');
    const reads = p.count('get-vlan-report');
    await p.context.saveVlanEdit();
    assert.deepEqual(p.alerts, ['Error: Invalid VRR VIP: x']);
    assert.equal(p.count('get-vlan-report'), reads);
    assert.equal(p.visible('edit-modal'), true);
});

// ---------------------------------------------------------------------------
// VRF Report: Edit BGP Profile
// ---------------------------------------------------------------------------

function vrfReport(state) {
    const p = open('vrf-report.html', {
        'get-bgp-profiles': () => ({ success: true, profiles: [{ name: 'EXIT' }], infra_vrfs: ['default'],
            bgp_profiles: { EXIT: { ipv4_unicast_af: { redistribute_connected_routes: true } } },
            ...(state.bgp === undefined ? {} : { bgp_profiles_revision: state.bgp }) }),
        'get-vrf-report': { success: true, vrfs: {}, device_count: 0 },
        'update-bgp-profile': () => state.answer,
    });
    return p;
}

test('Edit BGP Profile posts the revision of the file the form was filled from', async () => {
    const state = { bgp: 'b1', answer: conflict('bgp_profiles.yaml') };
    const p = vrfReport(state);
    await p.context.loadData();
    p.context.openEditBgpProfileModal('EXIT');
    p.element('edit-bgp-redistribute-static').checked = true;
    state.bgp = 'b2';
    await p.context.loadData();
    const reads = p.count('get-bgp-profiles');
    await p.context.saveBgpProfile();
    assert.deepEqual(p.posts('update-bgp-profile'), [{ original_name: 'EXIT', profile_name: 'EXIT',
        redistribute_connected: true, redistribute_static: true, export_to_evpn_type5: false, enable_evpn: false,
        peer_groups: {}, renamed_peer_groups: {}, removed_peer_groups: [], expected_revision: 'b1' }]);
    assert.deepEqual(p.alerts, [conflict('bgp_profiles.yaml').error + '\n\n' + HINT]);
    assert.equal(p.visible('edit-bgp-modal'), true);
    assert.equal(p.element('edit-bgp-redistribute-static').checked, true);
    assert.equal(p.count('get-bgp-profiles'), reads + 1);
    // Refused again while open; reopened it posts the current revision and is saved
    await p.context.saveBgpProfile();
    p.context.closeEditBgpProfileModal();
    await p.context.loadData();
    p.context.openEditBgpProfileModal('EXIT');
    state.answer = { success: true, message: 'BGP profile EXIT updated successfully', updated_hosts: [] };
    await p.context.saveBgpProfile();
    assert.deepEqual(p.revisions('update-bgp-profile'), ['b1', 'b1', 'b2']);
    assert.equal(p.alerts.at(-1), 'BGP profile updated successfully!');
    assert.equal(p.visible('edit-bgp-modal'), false);
});

test('VRF Report sends no revision when the backend returned none', async () => {
    const state = { answer: { success: true } };
    const p = vrfReport(state);
    await p.context.loadData();
    p.context.openEditBgpProfileModal('EXIT');
    await p.context.saveBgpProfile();
    assert.equal('expected_revision' in p.posts('update-bgp-profile')[0], false);
});

// ---------------------------------------------------------------------------
// Fabric Config: Edit VLAN, filled from get-device
// ---------------------------------------------------------------------------

function fabricConfig(state) {
    return open('fabric-config.html', {
        'get-device': () => ({ success: true, config: { lo_ip: '192.0.2.1/32', vlan_templates: ['VLAN_A'] },
            device_info: { hostname: 'leaf1', group: 'leaf', ip: null }, port_profiles: {}, vlan_to_vrf: { 100: 'blue' },
            vlan_profiles: { VLAN_A: { vlan_id: '100', vlan_count: 1, description: 'old', vrf: 'blue', l2vni: 100100,
                vrr_enabled: true, vrr_vip: VLAN_A.vrr_vip, even_ip: VLAN_A.even_ip, odd_ip: VLAN_A.odd_ip, ip: null,
                vlans: { 100: VLAN_A } } },
            vxlan_int_mapping: {}, revision: 'h1',
            ...(state.vlan === undefined ? {} : { vlan_profiles_revision: state.vlan }) }),
        'get-all-leaked-subnets': { success: true, leaked_subnets: {} },
        'get-vrfs': { success: true, vrfs: ['default', 'blue'] },
        'get-leaking-targets': { success: true, targets: [] },
        'update-vlan': () => state.answer,
    });
}
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
const modalText = p => p.element('output-modal-content').innerHTML.replace(/<[^>]+>/g, '');

test('Fabric Config Edit VLAN posts the vlan_profiles.yaml revision that came with the device', async () => {
    const state = { vlan: 'r1', answer: conflict('vlan_profiles.yaml') };
    const p = fabricConfig(state);
    await p.context.selectDevice('leaf1');
    await p.context.editVlan('VLAN_A');
    p.element('edit-vlan-description').value = 'new';
    const loads = p.count('get-device');
    state.vlan = 'r2';
    await p.context.saveVlanEdit();
    await settle();
    // The revision of vlan_profiles.yaml, not the one of the host_vars file
    assert.deepEqual(p.revisions('update-vlan'), ['r1']);
    assert.equal(p.element('output-modal-title').textContent, 'Error');
    assert.equal(modalText(p), conflict('vlan_profiles.yaml').error + ' ' + HINT);
    assert.equal(p.visible('vlan-edit-form-modal'), true);
    assert.equal(p.element('edit-vlan-description').value, 'new');
    assert.equal(p.count('get-device'), loads + 1);   // the device view behind the form is current
    assert.equal(p.element('btn-save-vlan-edit').disabled, false);
    // Refused again while open; reopened it posts the current revision
    await p.context.saveVlanEdit();
    await settle();
    p.context.closeEditFormModal();
    await p.context.editVlan('VLAN_A');
    state.answer = { success: true, profile_name: 'VLAN_A', renamed: false, updated_hosts: [] };
    await p.context.saveVlanEdit();
    await settle();
    assert.deepEqual(p.revisions('update-vlan'), ['r1', 'r1', 'r2']);
    assert.equal(p.element('output-modal-title').textContent, 'VLAN Updated');
    assert.equal(p.visible('vlan-edit-form-modal'), false);
});

test('Fabric Config Edit VLAN sends no revision when the backend returned none', async () => {
    const state = { answer: { success: true, profile_name: 'VLAN_A' } };
    const p = fabricConfig(state);
    await p.context.selectDevice('leaf1');
    await p.context.editVlan('VLAN_A');
    await p.context.saveVlanEdit();
    await settle();
    assert.equal('expected_revision' in p.posts('update-vlan')[0], false);
});

test('an empty list says where the project keeps its profiles', async () => {
    // "No VLAN profiles found" on a project that has them in vlan_profiles.yml
    const kept = key => `The ${key} of this project stand in group_vars/all/<${key}>.yml, and NFA reads another file.`;
    for (const known of [true, false]) {
        const elsewhere = key => (known ? { elsewhere: kept(key) } : {});
        const vlans = open('vlan-report.html', {
            'get-vlan-report': { success: true, vlan_profiles: {}, vlan_device_map: {}, host_vlans: [], ...elsewhere('vlan_profiles') },
            'get-port-profiles': { success: true, port_profiles: {}, ...elsewhere('sw_port_profiles') },
            'get-all-leaked-subnets': { success: true, leaked_subnets: {} },
        });
        await vlans.context.loadData();
        const vrfs = open('vrf-report.html', {
            'get-bgp-profiles': { success: true, profiles: [], bgp_profiles: {}, ...elsewhere('bgp_profiles') },
            'get-vrf-report': { success: true, vrfs: {} },
        });
        await vrfs.context.loadData();
        for (const [page, id, key, none] of [[vlans, 'content-area', 'vlan_profiles', 'No VLAN profiles found.'],
            [vlans, 'port-profiles-content', 'sw_port_profiles', 'No port profiles configured'],
            [vrfs, 'bgp-profiles-content', 'bgp_profiles', 'No BGP profiles defined (UNDERLAY profiles are hidden).']]) {
            const html = page.element(id).innerHTML;
            assert.ok(decode(html).includes(known ? kept(key) : none), html);
            assert.ok(!html.includes('<' + key), html);
        }
    }
});
