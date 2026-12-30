import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config page: its Create VLAN and Edit VLAN dialogs post to the same
// actions as the VLAN Report page. Run from the page's own script in a node vm.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
// Like a browser, an id the page markup does not declare is null
const pageIds = new Set([...page.replace(/<script[\s\S]*?<\/script>/g, '').matchAll(/\bid="([^"]+)"/g)].map(m => m[1]));

const attr = (attrs, name) => new RegExp(`\\b${name}="([^"]*)"`).exec(attrs)?.[1];
const kinds = {};
for (const [, attrs] of page.matchAll(/<input\b([^>]*)>/g)) {
    if (attr(attrs, 'id')) kinds[attr(attrs, 'id')] = attr(attrs, 'type') || 'text';
}
for (const [, attrs] of page.matchAll(/<select\b([^>]*)>/g)) kinds[attr(attrs, 'id')] = 'select';

class Element {
    constructor(kind = 'text') {
        this.kind = kind; this.options = []; this.style = {}; this.dataset = {}; this.textContent = '';
        this.disabled = false; this.html = ''; this.text = ''; this.on = false;
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
    }
    // The page assigns address strings to .checked; a checkbox holds a boolean
    get checked() { return this.on; }
    set checked(state) { this.on = Boolean(state); }
    get innerHTML() { return this.html; }
    set innerHTML(html) {
        this.html = String(html);
        if (this.kind !== 'select') return;
        this.options = [...this.html.matchAll(/<option value="([^"]*)"(?: data-routemap="([^"]*)")?[^>]*>([^<]*)<\/option>/g)]
            .map(([, value, routemap, text], index) => ({ value, textContent: text, selected: index === 0,
                dataset: routemap === undefined ? {} : { routemap } }));
    }
    get value() { return this.kind === 'select' ? (this.options.find(o => o.selected)?.value ?? '') : this.text; }
    set value(value) {
        const text = value === null || value === undefined ? '' : String(value);
        if (this.kind === 'select') {
            // Like a browser, a value no option carries selects nothing
            let found = false;
            for (const option of this.options) { option.selected = !found && option.value === text; found ||= option.selected; }
        } else if (this.kind === 'number') {
            // Like a browser, a number input drops text that is not a number
            this.text = /^-?\d+$/.test(text.trim()) ? text.trim() : '';
        } else {
            this.text = text;
        }
    }
    get selectedOptions() { return this.options.filter(o => o.selected); }
    reset() {}
    addEventListener() {}
}

const settle = () => new Promise(resolve => setImmediate(resolve));

// replies: action -> reply object or Error (the request fails)
function open(replies = {}) {
    const elements = new Map(), calls = [];
    const element = id => {
        if (!pageIds.has(id)) return null;
        if (!elements.has(id)) elements.set(id, new Element(kinds[id]));
        return elements.get(id);
    };
    const context = vm.createContext({
        console: { error() {}, log() {} },
        URLSearchParams,
        // init() stops at the auth check, the dialogs are driven directly
        NFAAuth: { check: async () => false },
        document: { getElementById: element, addEventListener() {} },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            if (replies[call.action] instanceof Error) throw replies[call.action];
            return { json: async () => replies[call.action] ?? { success: true } };
        },
    });
    vm.runInContext(script, context);
    const run = code => vm.runInContext(code, context);
    // The device view is reloaded after a save; it is not part of these dialogs
    run('selectDevice = async () => {};');
    return {
        element, calls, run,
        posts: action => calls.filter(c => c.action === action).map(c => c.body),
        seed(state) {
            context.seedState = state;
            run(Object.keys(state).map(name => `${name} = seedState.${name};`).join(' '));
        },
        set(id, props) { return Object.assign(element(id), props); },
        choose(id, value, routemap) {
            element(id).innerHTML = `<option value="${value}"${routemap ? ` data-routemap="${routemap}"` : ''}>${value}</option>`;
        },
        modal: () => ({ title: element('output-modal-title').textContent, html: element('output-modal-content').innerHTML }),
    };
}

test('the page declares the element the Edit VLAN dialog fills', () => {
    assert.ok(pageIds.has('edit-svi-locked-hint'), 'fabric-config.html has no element with id="edit-svi-locked-hint"');
});

// vlan_profiles as get-device returns it: the first VLAN flattened, the raw vlans next to it
const flat = (vlanId, vlan, vrrEnabled) => ({
    vlan_id: String(vlanId), vlan_count: 1, description: vlan.description || '', vrf: vlan.vrf || 'default',
    l2vni: vlan.l2vni ?? null, vrr_enabled: vrrEnabled, vrr_vip: vlan.vrr_vip ?? null, even_ip: vlan.even_ip ?? null,
    odd_ip: vlan.odd_ip ?? null, ip: vlan.ip ?? null, vlans: { [vlanId]: vlan },
});
const V4_VLAN = { description: 'bmc', l2vni: 100610, vrr_vip: '198.51.100.1/24', even_ip: '198.51.100.2/24',
    odd_ip: '198.51.100.3/24', vrr_vmac: '44:38:39:ff:06:10', vrf: 'mgt' };
const V6_VLAN = { description: 'v6', l2vni: 111, vrr_vmac: '44:38:39:ff:01:11', ipv6: true, vrr_vip6: 'fd00:111::1/64',
    even_ip6: 'fd00:111::2/64', odd_ip6: 'fd00:111::3/64', vrf: 'violet', ipv6_nd: { state: true } };
const PROFILES = { V4: flat(610, V4_VLAN, true), V6: flat(111, V6_VLAN, true) };
const V6_HINT = 'This VLAN has IPv6 SVI settings (even_ip6, odd_ip6, vrr_vip6, ipv6_nd) that this form cannot edit. ' +
    'Its SVI, VRF and VRR settings are kept as they are; only the profile name, description and L2VNI can be changed here.';

function editDialog(updateReply = { success: true }) {
    const p = open({ 'get-vrfs': { success: true, vrfs: ['default', 'mgt', 'violet'] }, 'update-vlan': updateReply });
    p.seed({ vlanProfiles: PROFILES });
    return p;
}

test('edit: the VRR MAC of the VLAN is shown and saved back', async () => {
    const p = editDialog();
    await p.run('editVlan("V4")');
    assert.equal(p.element('edit-vlan-vrr-vmac').value, '44:38:39:ff:06:10');
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, false);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'none');
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'V4', profile_name: 'V4', vlan_id: 610, description: 'bmc',
        l2vni: 100610, svi_enabled: true, vrr_enabled: true, vrf: 'mgt', vrr_vip: '198.51.100.1/24',
        even_ip: '198.51.100.2/24', odd_ip: '198.51.100.3/24', vrr_vmac: '44:38:39:ff:06:10' }]);
    assert.ok(!p.modal().html.includes('Note:'));
});

test('edit: an IPv6 SVI is shown as present and locked, the backend note is shown after the save', async () => {
    const p = editDialog({ success: true, warning: 'VLAN 111 has <IPv6> settings' });
    await p.run('editVlan("V4")');
    await p.run('editVlan("V6")');
    assert.equal(p.element('edit-vlan-svi-enabled').checked, true);
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, true);
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), false);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'block');
    assert.equal(p.element('edit-svi-locked-hint').textContent, V6_HINT);
    await p.run('saveVlanEdit()');
    // nothing of the VLAN opened before is posted
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'V6', profile_name: 'V6', vlan_id: 111, description: 'v6',
        l2vni: 111, svi_enabled: true, vrr_enabled: false, vrf: 'violet', gateway_ip: '' }]);
    assert.equal(p.modal().title, 'VLAN Updated');
    assert.ok(p.modal().html.includes('<div style="color: #ffb74d; margin-bottom: 10px;">Note: VLAN 111 has &lt;IPv6&gt; settings</div>'));
});

test('edit: the lock is gone when an IPv4 VLAN is opened next', async () => {
    const p = editDialog();
    await p.run('editVlan("V6")');
    await p.run('editVlan("V4")');
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, false);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'none');
    assert.equal(p.element('edit-svi-locked-hint').textContent, '');
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), true);
});

test('create dialog offers only VRFs a device defines', async () => {
    let p = open({ 'get-vrfs': { success: true, vrfs: ['blue', 'default', 'dmz', 'retired'], undefined_vrfs: ['retired'] } });
    p.run('openVlanModal()');
    await settle();
    assert.deepEqual(p.element('vlan-vrf').options.map(o => o.value), ['blue', 'default', 'dmz']);
    p = open({ 'get-vrfs': { success: true, vrfs: ['blue', 'default', 'dmz', 'retired'] } });
    p.run('openVlanModal()');
    await settle();
    assert.deepEqual(p.element('vlan-vrf').options.map(o => o.value), ['blue', 'default', 'dmz', 'retired']);
});

async function createVlan(replies, { leak = false, target = 'blue', gateway = '10.33.0.1/24' } = {}) {
    const p = open({ 'create-vlan': { success: true, vlan_profile: 'VLAN_330', port_profile: 'ACCESS_VLAN_330' }, ...replies });
    p.seed({ selectedDevice: 'edge-<1>' });
    p.set('vlan-description', { value: 'test' });
    p.set('vlan-id', { value: '330' });
    p.set('vlan-svi-enabled', { checked: true });
    p.choose('vlan-vrf', 'red');
    p.set('vlan-gateway-ip', { value: gateway });
    p.set('vlan-leaking-enabled', { checked: leak });
    if (target) p.choose('vlan-leak-target-vrf', target, 'IMPORT_X');
    else p.element('vlan-leak-target-vrf').innerHTML = '<option value="">No leaking configured for this VRF</option>';
    await p.run('createVlan()');
    return p;
}

test('create: a device that refuses the new VLAN is shown with the reason', async () => {
    let p = await createVlan({ 'assign-vlans': { success: false, error: 'uses VRF <red>' } });
    assert.deepEqual(p.posts('assign-vlans'), [{ device: 'edge-<1>', vlans: ['VLAN_330'] }]);
    // The VLAN is created for the selected device: without the assignment the
    // result is not a plain success
    assert.equal(p.modal().title, 'VLAN Created, Not Assigned');
    assert.ok(p.modal().html.includes('<p style="color: #ff9800;"><strong>Not assigned to edge-&lt;1&gt;:</strong> ' +
        'uses VRF &lt;red&gt;</p>'));
    assert.ok(!p.modal().html.includes('Assigned to:'));
    p = await createVlan({ 'assign-vlans': new Error('Failed to fetch') });
    assert.ok(p.modal().html.includes('<strong>Not assigned to edge-&lt;1&gt;:</strong> Failed to fetch</p>'));
    p = await createVlan({});
    assert.ok(p.modal().html.includes('<strong>Assigned to:</strong>') && !p.modal().html.includes('Not assigned to'));
});

test('create: a range the device refuses is shown with the reason', async () => {
    const p = open({ 'bulk-create-vlans': { success: true, created_vlans: [700, 701], created_profiles: ['RANGE'] },
        'assign-vlans': { success: false, error: 'X' } });
    p.seed({ selectedDevice: 'edge-1' });
    p.set('vlan-description', { value: 'range' });
    p.set('vlan-range-mode', { checked: true });
    p.set('vlan-start-id', { value: '700' });
    p.set('vlan-end-id', { value: '701' });
    p.set('vlan-range-profile-name', { value: 'RANGE' });
    await p.run('createVlan()');
    assert.deepEqual(p.posts('assign-vlans'), [{ device: 'edge-1', vlans: ['RANGE'] }]);
    // As for a single VLAN: created for the selected device, but not assigned
    assert.equal(p.modal().title, 'VLANs Created, Not Assigned');
    assert.ok(p.modal().html.includes('<strong>Not assigned to edge-1:</strong> X</p>'));
    assert.ok(!p.modal().html.includes('Assigned to:'));
});

test('create: a refused leak is shown, a confirmed one reads as before', async () => {
    let p = await createVlan({ 'add-subnet-leak': { success: false, error: 'No device has a <prefix-list>' } }, { leak: true });
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.33.0.0/24', route_map: 'IMPORT_X' }]);
    assert.ok(p.modal().html.includes('<p style="color: #ff6b6b;"><strong>Leaking failed:</strong> ' +
        'No device has a &lt;prefix-list&gt;</p>'));
    p = await createVlan({ 'add-subnet-leak': new Error('Failed to fetch') }, { leak: true });
    assert.ok(p.modal().html.includes('<strong>Leaking failed:</strong> Failed to fetch</p>'));
    p = await createVlan({ 'add-subnet-leak': { success: true, count: 2 } }, { leak: true });
    assert.ok(p.modal().html.includes('<p><strong>Leaking:</strong> 10.33.0.0/24 → blue (2 device(s))</p>'));
    p = await createVlan({ 'add-subnet-leak': { success: true, count: 1, not_on: 'Not leaked on edge-<2>' } }, { leak: true });
    assert.ok(p.modal().html.includes('(1 device(s))</p><p style="color: #ffb74d;">Not leaked on edge-&lt;2&gt;</p>'), p.modal().html);
    // count 0 with success: the subnet is already in the prefix-list
    p = await createVlan({ 'add-subnet-leak': { success: true, count: 0, already_present: ['edge-1'] } }, { leak: true });
    assert.ok(!p.modal().html.includes('Leaking'));
});

test('create: a confirmed leak names every VRF behind the route-map', async () => {
    const p = open({ 'create-vlan': { success: true, vlan_profile: 'VLAN_330', port_profile: 'ACCESS_VLAN_330' },
        'add-subnet-leak': { success: true, count: 2 } });
    p.seed({ selectedDevice: 'edge-1' });
    p.set('vlan-description', { value: 'test' });
    p.set('vlan-id', { value: '330' });
    p.set('vlan-svi-enabled', { checked: true });
    p.choose('vlan-vrf', 'red');
    p.set('vlan-gateway-ip', { value: '10.33.0.1/24' });
    p.set('vlan-leaking-enabled', { checked: true });
    // blue and green import through the same route-map, grey through another
    p.element('vlan-leak-target-vrf').innerHTML = '<option value="blue" data-routemap="IMPORT_X">blue</option>' +
        '<option value="green" data-routemap="IMPORT_X">green</option><option value="grey" data-routemap="IMPORT_Y">grey</option>';
    await p.run('createVlan()');
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.33.0.0/24', route_map: 'IMPORT_X' }]);
    assert.ok(p.modal().html.includes('<p><strong>Leaking:</strong> 10.33.0.0/24 → blue, green (2 device(s))</p>'), p.modal().html);
});

test('create: a ticked leak that is never attempted is reported', async () => {
    let p = await createVlan({}, { leak: true, target: '' });
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.ok(p.modal().html.includes('<p style="color: #ff6b6b;"><strong>Leaking failed:</strong> ' +
        'no target VRF was selected.</p>'));
    p = await createVlan({}, { leak: true, gateway: '10.33.0.1' });
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.ok(p.modal().html.includes('<p style="color: #ff6b6b;"><strong>Leaking failed:</strong> ' +
        'the SVI address is missing or has no /prefix length.</p>'));
    // not ticked: nothing was asked for
    p = await createVlan({}, { target: '' });
    assert.ok(!p.modal().html.includes('Leaking'));
});

test('edit: a newly ticked leak that is never attempted is reported, an existing leak stays quiet', async () => {
    const noTargets = '<option value="">No leaking configured for this VRF</option>';
    let p = editDialog();
    await p.run('editVlan("V4")');
    p.set('edit-vlan-leaking-enabled', { checked: true });
    p.element('edit-vlan-leak-target-vrf').innerHTML = noTargets;
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.ok(p.modal().html.includes('<p style="color: #ff6b6b;"><strong>Leaking failed:</strong> ' +
        'no target VRF was selected.</p>'));
    // leaked when the dialog opened and the target list did not load: the leak is left as it is
    p = editDialog();
    p.seed({ leakedSubnets: { '198.51.100.0/24': { target_vrf: 'blue', route_map: 'IMPORT_X' } } });
    await p.run('editVlan("V4")');
    await settle();
    assert.equal(p.element('edit-vlan-leaking-enabled').checked, true);
    p.element('edit-vlan-leak-target-vrf').innerHTML = noTargets;
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.deepEqual(p.posts('remove-subnet-leak'), []);
    assert.equal(p.modal().title, 'VLAN Updated');
    assert.ok(!p.modal().html.includes('Leaking'));
});
