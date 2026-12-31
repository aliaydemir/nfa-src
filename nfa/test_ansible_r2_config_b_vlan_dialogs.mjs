import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config page, Edit VLAN / Create VLAN / Create VRF dialogs, run from
// the page's own script in a node vm:
// - Edit VLAN reads "has an SVI" from the raw VLAN entry, so an L2-only VLAN
//   opens with SVI off and an unchanged save posts no SVI.
// - Every open starts from an empty SVI form: nothing of the VLAN opened
//   before is shown or posted.
// - Create VLAN names the selected device in its request, and a VLAN that was
//   created but not assigned is not announced as a plain success.
// - Refusal texts and request errors, which quote inventory names, are shown
//   as text.
// - Create VRF shows the reason when the device already has the VRF.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

const attr = (attrs, name) => new RegExp(`\\b${name}="([^"]*)"`).exec(attrs)?.[1];
const kinds = {};
for (const [, attrs] of page.matchAll(/<input\b([^>]*)>/g)) {
    if (attr(attrs, 'id')) kinds[attr(attrs, 'id')] = attr(attrs, 'type') || 'text';
}
for (const [, attrs] of page.matchAll(/<select\b([^>]*)>/g)) kinds[attr(attrs, 'id')] = 'select';
// Only elements the page markup defines exist: a dialog that loses a field fails here
const PAGE_IDS = new Set([...page.matchAll(/<[a-z0-9]+\b[^>]*\bid="([^"]+)"/g)].map(m => m[1]));

class Element {
    constructor(kind = 'text') {
        this.kind = kind; this.options = []; this.style = {}; this.dataset = {}; this.textContent = '';
        this.disabled = false; this.html = ''; this.text = ''; this.on = false; this.className = '';
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
    }
    get checked() { return this.on; }
    set checked(state) { this.on = Boolean(state); }
    get innerHTML() { return this.html; }
    // Like a browser, new markup rebuilds the options of a select and shows the first one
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
        assert.ok(PAGE_IDS.has(id), `the page has no element #${id}`);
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
            await replies.meanwhile?.(call.action);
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
        choose(id, value) { element(id).innerHTML = `<option value="${value}">${value}</option>`; },
        modal: () => ({ title: element('output-modal-title').textContent, html: element('output-modal-content').innerHTML,
            header: element('output-modal-header').className }),
    };
}

// vlan_profiles as get-device returns it: the first VLAN flattened (its vrf
// filled with 'default' when it has none), the raw vlans next to it
const flat = (vlanId, vlan, vrrEnabled) => ({
    vlan_id: String(vlanId), vlan_count: 1, description: vlan.description || '', vrf: vlan.vrf || 'default',
    l2vni: vlan.l2vni ?? null, vrr_enabled: vrrEnabled, vrr_vip: vlan.vrr_vip ?? null, even_ip: vlan.even_ip ?? null,
    odd_ip: vlan.odd_ip ?? null, ip: vlan.ip ?? null, vlans: { [vlanId]: vlan },
});
const VRR_VLAN = { description: 'bmc', l2vni: 100610, vrr_vip: '198.51.100.1/24', even_ip: '198.51.100.2/24',
    odd_ip: '198.51.100.3/24', vrr_vmac: '44:38:39:ff:06:10', vrf: 'mgt' };
const GW_VLAN = { description: 'gw', l2vni: 100612, ip: '203.0.113.1/24', vrf: 'blue' };
const GW_NO_VRF_VLAN = { description: 'gw', l2vni: 100620, ip: '198.51.100.129/25' };
const L2_VLAN = { description: 'l2', l2vni: 100602 };
const V6_ONLY_VLAN = { description: 'v6', l2vni: 100111, ip6: 'fd00:111::1/64' };
// 'default' is not the first entry, as in a sorted VRF list
const VRFS = ['blue', 'default', 'mgt'];
const SVI_ADDRESS_IDS = ['edit-vlan-vrr-vip', 'edit-vlan-even-ip', 'edit-vlan-odd-ip', 'edit-vlan-vrr-vmac',
    'edit-vlan-gateway-ip'];

function editDialog(profiles, updateReply = { success: true }) {
    const p = open({ 'get-vrfs': { success: true, vrfs: VRFS }, 'update-vlan': updateReply });
    p.seed({ vlanProfiles: profiles });
    return p;
}

// ---- Edit VLAN: SVI state of an L2-only VLAN --------------------------------

test('edit: an L2-only VLAN opens with SVI off and an unchanged save posts no SVI', async () => {
    const p = editDialog({ V4: flat(610, VRR_VLAN, true), L2: flat(602, L2_VLAN, false) });
    // the flattened profile carries a vrf although the VLAN has none
    assert.equal(p.run('vlanProfiles.L2.vrf'), 'default');
    await p.run('editVlan("V4")');
    await p.run('editVlan("L2")');
    assert.equal(p.element('edit-vlan-svi-enabled').checked, false);
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, false);
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), false);
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'L2', profile_name: 'L2', vlan_id: 602, description: 'l2',
        l2vni: 100602, svi_enabled: false, vrr_enabled: false }]);
});

test('create: the VLAN ID fills the name and the L2VNI, and leaves what was typed by hand', () => {
    const p = open(), type = (id, text) => { p.element(id).value = text; if (id === 'vlan-id') p.run('updateL2VNI()'); };
    const shown = () => [p.element('vlan-profile-name').value, p.element('vlan-l2vni').value];
    for (const text of ['3', '30', '301']) type('vlan-id', text);
    assert.deepEqual(shown(), ['VLAN_301', '100301']);
    type('vlan-profile-name', 'STORAGE');
    type('vlan-id', '302');
    assert.deepEqual(shown(), ['STORAGE', '100302']);
    type('vlan-l2vni', '20302');
    type('vlan-id', '303');
    assert.deepEqual(shown(), ['STORAGE', '20302']);
    // The form is emptied when it opens again
    type('vlan-profile-name', ''); type('vlan-l2vni', ''); type('vlan-id', '9');
    assert.deepEqual(shown(), ['VLAN_9', '100009']);
});

test('edit: the form and the answer name every device with the VLAN, not only the one it was opened on', async () => {
    const leaves = ['leaf-1', 'leaf-2', 'leaf-3', 'leaf-4'];
    for (const [devices, named] of [[leaves, 'leaf-1, leaf-2, leaf-3, leaf-4'], [[...Array(12).keys()].map(n => `leaf-${n}`), 'leaf-7 and 4 more'], [['leaf-1'], '']]) {
        const p = open({ 'get-vrfs': { success: true, vrfs: VRFS }, 'update-vlan': { success: true, devices }, 'get-vlan-report': { success: true, vlan_device_map: { V4: devices, L2: [] } } });
        p.seed({ vlanProfiles: { V4: flat(610, VRR_VLAN, true), L2: flat(602, L2_VLAN, false) } });
        await p.run('editVlan("V4")');
        await settle(); await settle();
        const line = p.element('edit-vlan-devices').textContent;
        assert.equal(line.startsWith(`A change here reaches all ${devices.length} devices`), !!named, line);
        assert.ok(line.includes(named), line);
        await p.run('saveVlanEdit()');
        assert.equal(p.modal().html.includes('Each of them needs Generate and Deploy'), !!named);
        await p.run('editVlan("L2")');
        await settle();
        assert.equal(p.element('edit-vlan-devices').textContent, '');
    }
});

test('edit: ticking SVI on an L2-only VLAN starts from an empty form in VRF default', async () => {
    const p = editDialog({ V4: flat(610, VRR_VLAN, true), L2: flat(602, L2_VLAN, false) });
    await p.run('editVlan("V4")');
    await p.run('editVlan("L2")');
    p.set('edit-vlan-svi-enabled', { checked: true });
    p.run('toggleEditSviFields()');
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), true);
    assert.equal(p.element('edit-vlan-vrf').value, 'default');
    assert.equal(p.element('edit-vlan-vrr-enabled').checked, false);
    assert.equal(p.element('edit-vrr-fields').classList.contains('visible'), false);
    assert.equal(p.element('edit-single-ip-field').style.display, 'block');
    for (const id of SVI_ADDRESS_IDS) assert.equal(p.element(id).value, '', id);
});

test('edit: an SVI without a vrf key is still shown as an SVI in VRF default', async () => {
    const p = editDialog({ GW: flat(620, GW_NO_VRF_VLAN, false) });
    await p.run('editVlan("GW")');
    assert.equal(p.element('edit-vlan-svi-enabled').checked, true);
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), true);
    assert.equal(p.element('edit-vlan-vrf').value, 'default');
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'GW', profile_name: 'GW', vlan_id: 620, description: 'gw',
        l2vni: 100620, svi_enabled: true, vrr_enabled: false, vrf: 'default', gateway_ip: '198.51.100.129/25' }]);
});

test('edit: an IPv6-only SVI without a vrf key stays shown as present and locked', async () => {
    const p = editDialog({ V6: flat(111, V6_ONLY_VLAN, false) });
    await p.run('editVlan("V6")');
    assert.equal(p.element('edit-vlan-svi-enabled').checked, true);
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, true);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'block');
    await p.run('saveVlanEdit()');
    assert.equal(p.posts('update-vlan')[0].svi_enabled, true);
});

test('edit: of a profile with several VLANs only the name can be changed, and a rename leaves its leaks alone', async () => {
    const l2 = { vlan_id: '700-701', vlan_count: 2, description: 'range', vrf: 'default', l2vni: 100701,
        vrr_enabled: false, vrr_vip: null, even_ip: null, odd_ip: null, ip: null,
        vlans: { 700: { description: 'range', l2vni: 100700 }, 701: { description: 'range', l2vni: 100701 } } };
    const l3 = { vlan_id: '710-711', vlan_count: 2, description: 'first', vrf: 'blue', l2vni: 100711,
        vrr_enabled: false, vrr_vip: null, even_ip: null, odd_ip: null, ip: '198.51.100.1/24',
        vlans: { 710: { description: 'first', l2vni: 100710, vrf: 'blue', ip: '198.51.100.1/24' }, 711: { description: 'second', l2vni: 100711 } } };
    const p = editDialog({ L2: l2, L3: l3, ONE: flat(612, GW_VLAN, false) });
    p.seed({ leakedSubnets: { '198.51.100.0/24': { route_map: 'RM_BLUE', target_vrfs: ['default'] } } });
    const fields = ['edit-vlan-description', 'edit-vlan-l2vni', 'edit-vlan-svi-enabled'];
    for (const [name, ids] of [['L2', '700-701'], ['L3', '710-711']]) {
        await p.run(`editVlan("${name}")`);
        for (const id of fields) assert.equal(p.element(id).disabled, true, id);
        assert.equal(p.element('edit-vlan-description').value, '');
        assert.equal(p.element('edit-vlan-l2vni').value, '');
        assert.equal(p.element('edit-vlan-svi-enabled').checked, false);
        assert.equal(p.element('edit-svi-fields').classList.contains('visible'), false);
        assert.equal(p.element('edit-svi-locked-hint').style.display, 'block');
        assert.match(p.element('edit-svi-locked-hint').textContent, new RegExp(`holds 2 VLANs \\(${ids}\\)\\. Only the profile name`));
    }
    p.element('edit-vlan-profile-name').value = 'RENAMED';
    await p.run('saveVlanEdit()');
    const [posted] = p.posts('update-vlan');
    assert.equal(posted.profile_name, 'RENAMED');
    assert.ok(Number.isNaN(posted.vlan_id) || posted.vlan_id === null);
    assert.equal(posted.svi_enabled, false);
    assert.equal('vrf' in posted, false);
    assert.deepEqual(p.posts('remove-subnet-leak'), []);
    // The next VLAN opens with all of its fields again
    await p.run('editVlan("ONE")');
    for (const id of fields) assert.equal(p.element(id).disabled, false, id);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'none');
});

// ---- Edit VLAN: nothing of the VLAN opened before ---------------------------

test('edit: a VLAN opens with its own SVI addresses, never those of the VLAN opened before', async () => {
    const p = editDialog({ V4: flat(610, VRR_VLAN, true), GW: flat(612, GW_VLAN, false), L2: flat(602, L2_VLAN, false) });
    const vrrIds = SVI_ADDRESS_IDS.slice(0, 4);
    await p.run('editVlan("V4")');
    await p.run('editVlan("GW")');
    for (const id of vrrIds) assert.equal(p.element(id).value, '', id);
    assert.equal(p.element('edit-vlan-gateway-ip').value, '203.0.113.1/24');
    // VRR ticked by hand: the addresses of V4 are neither shown nor posted
    p.set('edit-vlan-vrr-enabled', { checked: true });
    p.run('toggleEditVrrFields()');
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'GW', profile_name: 'GW', vlan_id: 612, description: 'gw',
        l2vni: 100612, svi_enabled: true, vrr_enabled: true, vrf: 'blue', vrr_vip: '', even_ip: '', odd_ip: '' }]);

    // the other direction: the gateway of GW is not left in the form of V4
    await p.run('editVlan("GW")');
    await p.run('editVlan("V4")');
    assert.equal(p.element('edit-vlan-gateway-ip').value, '');
    assert.equal(p.element('edit-vlan-vrr-vip').value, '198.51.100.1/24');
    assert.equal(p.element('edit-vlan-vrr-vmac').value, '44:38:39:ff:06:10');
    assert.equal(p.element('edit-vlan-vrr-enabled').checked, true);
    assert.equal(p.element('edit-vrr-fields').classList.contains('visible'), true);
    assert.equal(p.element('edit-single-ip-field').style.display, 'none');

    await p.run('editVlan("L2")');
    for (const id of SVI_ADDRESS_IDS) assert.equal(p.element(id).value, '', id);
    assert.equal(p.element('edit-vlan-vrr-enabled').checked, false);
});

test('edit: an unchanged save of a VRR VLAN and of a gateway VLAN posts what it did before', async () => {
    const p = editDialog({ V4: flat(610, VRR_VLAN, true), GW: flat(612, GW_VLAN, false) });
    await p.run('editVlan("GW")');
    await p.run('editVlan("V4")');
    await p.run('saveVlanEdit()');
    await p.run('editVlan("GW")');
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [
        { original_name: 'V4', profile_name: 'V4', vlan_id: 610, description: 'bmc', l2vni: 100610, svi_enabled: true,
            vrr_enabled: true, vrf: 'mgt', vrr_vip: '198.51.100.1/24', even_ip: '198.51.100.2/24',
            odd_ip: '198.51.100.3/24', vrr_vmac: '44:38:39:ff:06:10' },
        { original_name: 'GW', profile_name: 'GW', vlan_id: 612, description: 'gw', l2vni: 100612, svi_enabled: true,
            vrr_enabled: false, vrf: 'blue', gateway_ip: '203.0.113.1/24' },
    ]);
});

// ---- Create VLAN: the selected device ---------------------------------------

async function createVlan(replies, device = 'edge-<1>') {
    const p = open({ 'create-vlan': { success: true, vlan_profile: 'VLAN_330', port_profile: 'ACCESS_VLAN_330' }, ...replies });
    if (device) p.seed({ selectedDevice: device });
    p.set('vlan-description', { value: 'test' });
    p.set('vlan-id', { value: '330' });
    p.set('vlan-svi-enabled', { checked: true });
    p.choose('vlan-vrf', 'red');
    p.set('vlan-gateway-ip', { value: '10.33.0.1/24' });
    await p.run('createVlan()');
    return p;
}

async function createRange(replies, device = 'edge-1') {
    const p = open({ 'bulk-create-vlans': { success: true, created_vlans: [700, 701], created_profiles: ['RANGE'] }, ...replies });
    if (device) p.seed({ selectedDevice: device });
    p.set('vlan-description', { value: 'range' });
    p.set('vlan-range-mode', { checked: true });
    p.set('vlan-start-id', { value: '700' });
    p.set('vlan-end-id', { value: '701' });
    p.set('vlan-range-profile-name', { value: 'RANGE' });
    await p.run('createVlan()');
    return p;
}

test('create: the request names the selected device, and none when no device is selected', async () => {
    let p = await createVlan({});
    assert.equal(p.posts('create-vlan')[0].device, 'edge-<1>');
    p = await createRange({});
    assert.equal(p.posts('bulk-create-vlans')[0].device, 'edge-1');
    p = await createVlan({}, null);
    assert.equal('device' in p.posts('create-vlan')[0], false);
    p = await createRange({}, null);
    assert.equal('device' in p.posts('bulk-create-vlans')[0], false);
});

test('create, assign, remove: a change is for the device it was asked for, not the one shown when the answer comes', async () => {
    let p = null;
    const replies = { meanwhile: () => p.seed({ selectedDevice: 'edge-2' }) };
    for (const id of ['330', '']) {
        p = open({ ...replies, 'create-vlan': { success: true, vlan_profile: 'VLAN_330' }, 'bulk-create-vlans': { success: true, created_profiles: ['RANGE'] } });
        p.seed({ selectedDevice: 'edge-1' });
        p.set('vlan-description', { value: 'test' });
        p.set('vlan-id', { value: id });
        p.set('vlan-range-mode', { checked: !id });
        p.set('vlan-start-id', { value: '700' });
        p.set('vlan-end-id', { value: '701' });
        await p.run('createVlan()');
        assert.deepEqual(p.posts('assign-vlans'), [{ device: 'edge-1', vlans: [id ? 'VLAN_330' : 'RANGE'] }]);
        assert.ok(p.modal().html.includes('<strong>Assigned to:</strong> edge-1<'), p.modal().html);
    }
    for (const run of ['unassignVlan("VLAN_330")', 'unassigningVrfName = "red"; confirmUnassignVrfAction()']) {
        p = open(replies);
        p.seed({ selectedDevice: 'edge-1' });
        await p.run(run);
        assert.ok(p.modal().html.includes(' removed from edge-1<'), p.modal().html);
    }
});

test('create: the form that was opened for the next VLAN stays open when the answer to the first one comes', async () => {
    for (const again of [true, false]) {
        let p = null;
        const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(resolve => setImmediate(resolve)); };
        const next = async () => {
            p.run('closeVlanModal(); openVlanModal()');
            await settle();
            p.set('vlan-id', { value: '331' });
        };
        p = open({ 'create-vlan': { success: true, vlan_profile: 'VLAN_330' }, 'get-vrfs': { success: true, vrfs: ['default'] },
            meanwhile: action => action === 'create-vlan' && again ? next() : null });
        p.run('openVlanModal()');
        await settle();
        p.set('vlan-description', { value: 'test' });
        p.set('vlan-id', { value: '330' });
        await p.run('createVlan()');
        assert.equal(p.posts('create-vlan')[0].vlan_id, 330);
        assert.equal(p.element('vlan-modal').classList.contains('visible'), again);
        if (again) assert.equal(p.element('vlan-id').value, '331');
        assert.doesNotMatch(p.element('btn-create-vlan').textContent, /Assigning|Creating/);     // it stayed so for good
    }
});

test('create: a VLAN that was created but not assigned is not shown as a plain success', async () => {
    let p = await createVlan({ 'assign-vlans': { success: false, error: 'uses VRF <red>' } });
    assert.equal(p.modal().title, 'VLAN Created, Not Assigned');
    assert.equal(p.modal().header, 'output-modal-header warning');
    assert.ok(p.modal().html.includes('<strong>Not assigned to edge-&lt;1&gt;:</strong> uses VRF &lt;red&gt;</p>'));
    p = await createVlan({ 'assign-vlans': new Error('Failed to fetch') });
    assert.equal(p.modal().title, 'VLAN Created, Not Assigned');
    assert.equal(p.modal().header, 'output-modal-header warning');
    p = await createVlan({});
    assert.equal(p.modal().title, 'VLAN Created');
    assert.equal(p.modal().header, 'output-modal-header success');
    // "Not Checked" was a sentence of 1,214 pixels in a box of 900
    assert.match(page, /\.output-modal-body pre \{[^}]*white-space: pre-wrap;/);
    // no device selected: nothing to assign, nothing missing
    p = await createVlan({}, null);
    assert.deepEqual(p.posts('assign-vlans'), []);
    assert.equal(p.modal().title, 'VLAN Created');
    assert.equal(p.modal().header, 'output-modal-header success');
});

test('create: what the server says about other devices is shown as text', async () => {
    const warning = 'On other devices the L3VNI of a VRF uses VLAN 330 (VRF <red>); they cannot get this profile';
    for (const p of [await createVlan({ 'create-vlan': { success: true, vlan_profile: 'VLAN_330', port_profile: 'ACCESS_VLAN_330', warning } }),
        await createRange({ 'bulk-create-vlans': { success: true, created_vlans: [700, 701], created_profiles: ['RANGE'], warning } })]) {
        assert.ok(p.modal().html.includes(warning.replace('<red>', '&lt;red&gt;')), p.modal().html);
        assert.equal(p.modal().header, 'output-modal-header success');
    }
});

test('create: a range that was created but not assigned is not shown as a plain success', async () => {
    let p = await createRange({ 'assign-vlans': { success: false, error: 'X' } });
    assert.equal(p.modal().title, 'VLANs Created, Not Assigned');
    assert.equal(p.modal().header, 'output-modal-header warning');
    assert.ok(p.modal().html.includes('<strong>Not assigned to edge-1:</strong> X</p>'));
    p = await createRange({});
    assert.equal(p.modal().title, 'VLANs Created');
    assert.equal(p.modal().header, 'output-modal-header success');
});

test('create: a VLAN the selected device cannot take is refused as a whole', async () => {
    let p = await createVlan({ 'create-vlan': { success: false, error: 'uses VRF red. Nothing was created.' } });
    assert.equal(p.posts('create-vlan')[0].device, 'edge-<1>');
    assert.deepEqual(p.posts('assign-vlans'), []);
    assert.equal(p.modal().title, 'VLAN Creation Failed');
    assert.equal(p.modal().header, 'output-modal-header error');
    assert.ok(p.modal().html.includes('<div style="color: #ccc;">uses VRF red. Nothing was created.</div>'));
    p = await createRange({ 'bulk-create-vlans': { success: false, error: 'VLAN 700 is already defined. Nothing was created.' } });
    assert.deepEqual(p.posts('assign-vlans'), []);
    assert.equal(p.modal().title, 'Creation Failed');
    assert.ok(p.modal().html.includes('<div style="color: #ccc;">VLAN 700 is already defined. Nothing was created.</div>'));
});

// ---- Create / Edit VLAN: refusal texts are text -----------------------------

test('create and edit: a refusal or a failed request that quotes an inventory name is shown as text', async () => {
    const NAME = '<img src=x onerror=alert(1)>', ESC = '&lt;img src=x onerror=alert(1)&gt;';
    const refusal = { success: false, error: `L2VNI 13999 is already used by VLAN 3999 (profile ${NAME}). Pick another L2VNI.` };
    const shown = `L2VNI 13999 is already used by VLAN 3999 (profile ${ESC}). Pick another L2VNI.`;

    // createVlan, single VLAN
    let p = await createVlan({ 'create-vlan': refusal });
    assert.equal(p.modal().title, 'VLAN Creation Failed');
    assert.ok(p.modal().html.includes(`<div style="color: #ccc;">${shown}</div>`));
    assert.ok(!p.modal().html.includes('<img'));
    p = await createVlan({ 'create-vlan': new Error(`net ${NAME}`) });
    assert.equal(p.modal().html, `<div style="color: #ff6b6b;">net ${ESC}</div>`);
    p = await createVlan({ 'create-vlan': { success: false } });
    assert.ok(p.modal().html.includes('<div style="color: #ccc;">Unknown error</div>'));

    // createVlan, range
    p = await createRange({ 'bulk-create-vlans': { success: false, error: `VLAN ID 701 already exists in profile ${NAME}` } });
    assert.equal(p.modal().title, 'Creation Failed');
    assert.ok(p.modal().html.includes(`<div style="color: #ccc;">VLAN ID 701 already exists in profile ${ESC}</div>`));
    assert.ok(!p.modal().html.includes('<img'));
    p = await createRange({ 'bulk-create-vlans': new Error(`net ${NAME}`) });
    assert.equal(p.modal().html, `<div style="color: #ff6b6b;">net ${ESC}</div>`);
    p = await createRange({ 'bulk-create-vlans': { success: false } });
    assert.ok(p.modal().html.includes('<div style="color: #ccc;">Unknown error</div>'));

    // saveVlanEdit
    const edit = async reply => {
        const q = editDialog({ V4: flat(610, VRR_VLAN, true) }, reply);
        await q.run('editVlan("V4")');
        await q.run('saveVlanEdit()');
        return q.modal();
    };
    let m = await edit(refusal);
    assert.equal(m.title, 'Error');
    assert.equal(m.html, `<div style="color: #ff6b6b;">Error: ${shown}</div>`);
    m = await edit({ success: false });
    assert.equal(m.html, '<div style="color: #ff6b6b;">Error: Unknown error</div>');
    m = await edit(new Error(`net ${NAME}`));
    assert.equal(m.html, `<div style="color: #ff6b6b;">Failed to update VLAN: net ${ESC}</div>`);
});

// ---- Create VRF: the reason of a refusal ------------------------------------

async function createVrf(result) {
    const p = open({ 'create-vrf-bulk': result });
    p.seed({ selectedDevice: 'leaf1' });
    p.set('vrf-name', { value: 'green' });
    p.set('vrf-l3vni', { value: '10002' });
    p.choose('vrf-bgp-profile', 'POD_OVERLAY_LEAF');
    await p.run('createVrf()');
    await settle();
    return p;
}

test('create VRF: a VRF the device already has is refused with the reason', async () => {
    const p = await createVrf({ success: false, vrf_name: 'green', devices_created: 0, devices_list: [],
        devices_skipped: ['leaf1'], warning: 'VRF already existed (skipped) on: leaf1' });
    assert.equal(p.posts('create-vrf-bulk').length, 1);
    assert.equal(p.modal().title, 'Error');
    assert.equal(p.modal().html, '<div style="color: #ff6b6b;">Error: VRF already existed (skipped) on: leaf1</div>');
});

test('create VRF: an error is shown in preference to a warning, and both are text', async () => {
    let p = await createVrf({ success: false, devices_created: 0, devices_list: [], devices_skipped: [],
        device_errors: { leaf1: 'VLAN 4001 is already the L3VNI VLAN of VRF red' },
        error: 'VRF was not created on any device: leaf1: VLAN 4001 is already the L3VNI VLAN of VRF red',
        warning: 'No profile found that imports from shared' });
    assert.equal(p.modal().html, '<div style="color: #ff6b6b;">Error: VRF was not created on any device: leaf1: ' +
        'VLAN 4001 is already the L3VNI VLAN of VRF red</div>');
    p = await createVrf({ success: false, warning: 'VRF already existed (skipped) on: <b>leaf1' });
    assert.equal(p.modal().html, '<div style="color: #ff6b6b;">Error: VRF already existed (skipped) on: &lt;b&gt;leaf1</div>');
    p = await createVrf({ success: false });
    assert.equal(p.modal().html, '<div style="color: #ff6b6b;">Error: Unknown error</div>');
});

test('create VRF: the VXLAN interface VLAN is posted as typed', async () => {
    const post = async typed => {
        const p = open({ 'create-vrf-bulk': { success: true } });
        p.seed({ selectedDevice: 'leaf1' });
        p.set('vrf-name', { value: 'green' });
        p.set('vrf-l3vni', { value: '10002' });
        p.set('vrf-vxlan-int', { value: typed });
        p.choose('vrf-bgp-profile', 'POD_OVERLAY_LEAF');
        await p.run('createVrf()');
        await settle();
        return p.posts('create-vrf-bulk')[0].vxlan_int;
    };
    // 0 reaches the server, which refuses it; it is not read as "no VLAN"
    assert.equal(await post('0'), '0');
    assert.equal(await post('4063'), '4063');
    assert.equal(await post(''), null);
});

test('create VRF: text the browser could not read as a number is refused on the page', async () => {
    const p = open({ 'create-vrf-bulk': { success: true } });
    p.seed({ selectedDevice: 'leaf1' });
    p.set('vrf-name', { value: 'green' });
    p.set('vrf-l3vni', { value: '10002' });
    p.set('vrf-vxlan-int', { value: '', validity: { badInput: true } });
    p.choose('vrf-bgp-profile', 'POD_OVERLAY_LEAF');
    await p.run('createVrf()');
    await settle();
    assert.deepEqual(p.posts('create-vrf-bulk'), []);
    assert.equal(p.modal().html, '<div style="color: #ff6b6b;">Invalid VXLAN Interface VLAN (must be 1-4094)</div>');
});

test('create VRF: the server warning is shown with route leaking as well, names as text', async () => {
    const run = async result => {
        const p = open({ 'create-vrf-bulk': result });
        p.seed({ selectedDevice: 'leaf<1>' });
        p.set('vrf-name', { value: 'gr<b>een' });
        p.set('vrf-l3vni', { value: '10002' });
        p.choose('vrf-bgp-profile', 'POD_OVERLAY_LEAF');
        await p.run('createVrf()');
        await settle();
        return p.modal();
    };
    const warning = 'Not checked: <group_vars/pod1/vrfs.yaml>';
    const shown = '<div style="color: #ff9800; margin-bottom: 10px;">⚠ Not checked: &lt;group_vars/pod1/vrfs.yaml&gt;</div>';
    let m = await run({ success: true, leaking_configured: true, tenant_profile: 'T', shared_profile: 'S', warning });
    assert.equal(m.title, 'VRF Created');
    assert.ok(m.html.includes('Route leaking configured'));
    assert.ok(m.html.includes(shown), m.html);
    assert.ok(m.html.includes('✓ VRF "gr&lt;b&gt;een" created on leaf&lt;1&gt;'), m.html);
    assert.ok(m.html.includes('to import from gr&lt;b&gt;een'), m.html);
    assert.ok(!m.html.includes('<b>') && !m.html.includes('<1>'));
    m = await run({ success: true, warning });
    assert.ok(m.html.includes(shown), m.html);
    m = await run({ success: true });
    assert.ok(!m.html.includes('⚠'));
});

// ---- Delete VLAN: a leak of the subnet stays behind and is named --------------

const LEAK = { '198.51.100.0/24': { target_vrf: 'blue', target_vrfs: ['blue', 'red<1>'], route_map: 'IMPORT_X' } };

test('delete: the dialog and the result name the leak that deleting the VLAN leaves behind', async () => {
    const p = open({ 'get-vlan-report': { success: true, vlan_device_map: {} }, 'delete-vlan': { success: true } });
    p.seed({ vlanProfiles: { V4: flat(610, VRR_VLAN, true), L2: flat(602, L2_VLAN, false) }, leakedSubnets: LEAK });
    await p.run('confirmDeleteVlan("V4")');
    const note = p.element('delete-vlan-leak-note');
    assert.equal(note.style.display, 'block');
    assert.equal(note.textContent, 'Subnet 198.51.100.0/24 of this VLAN is leaked to blue, red<1> (prefix-list IMPORT_X). ' +
        'Deleting the VLAN does not remove that entry. To remove it, cancel, open Edit and untick "Add Subnet to Leaking" first.');
    await p.run('deleteVlan()');
    await settle();
    assert.equal(p.modal().title, 'VLAN Deleted');
    assert.ok(p.modal().html.includes('<p style="color: #ffb74d;">Note: the leak was not removed. Subnet 198.51.100.0/24 is ' +
        'still in prefix-list IMPORT_X (leaked to blue, red&lt;1&gt;). Remove the entry from the device policies by hand, ' +
        'or it applies again when the subnet is reused.</p>'), p.modal().html);

    // A VLAN without a leak, opened after one with a leak, shows no note
    await p.run('confirmDeleteVlan("L2")');
    assert.equal(note.style.display, 'none');
    assert.equal(note.textContent, '');
    await p.run('deleteVlan()');
    await settle();
    assert.ok(!p.modal().html.includes('leak'), p.modal().html);
});

test('delete: a leak answer of an older server (one target only) is still named', async () => {
    const p = open({ 'get-vlan-report': { success: true, vlan_device_map: {} } });
    p.seed({ vlanProfiles: { V4: flat(610, VRR_VLAN, true) },
        leakedSubnets: { '198.51.100.0/24': { target_vrf: 'blue', route_map: 'IMPORT_X' } } });
    await p.run('confirmDeleteVlan("V4")');
    assert.match(p.element('delete-vlan-leak-note').textContent, /is leaked to blue \(prefix-list IMPORT_X\)/);
});

// ---- port profiles that create-vlan reused and delete-vlan kept ---------------

test('create: a port profile that already existed is not announced as created', async () => {
    const create = async reply => {
        const p = open({ 'create-vlan': { success: true, vlan_profile: 'VLAN_330', port_profile: 'ACCESS_VLAN_330', ...reply } });
        p.seed({ selectedDevice: 'leaf1' });
        p.set('vlan-description', { value: 'test' });
        p.set('vlan-id', { value: '330' });
        await p.run('createVlan()');
        await settle();
        return p.modal().html;
    };
    assert.ok((await create({ port_profile_created: false }))
        .includes('<p><strong>Port Profile:</strong> ACCESS_VLAN_330 (already existed, left as it is)</p>'));
    assert.ok((await create({ port_profile_created: true })).includes('<p><strong>Port Profile:</strong> ACCESS_VLAN_330</p>'));
    // the answer of a server that does not say
    assert.ok((await create({})).includes('<p><strong>Port Profile:</strong> ACCESS_VLAN_330</p>'));
    const without = await create({ port_profile: null, port_profile_created: false, warning: 'Port profile ACCESS_VLAN_330 was not created.' });
    assert.ok(!without.includes('Port Profile:') && without.includes('Port profile ACCESS_VLAN_330 was not created.'), without);
});

test('delete: a port profile that was kept is named with the reason', async () => {
    const p = open({ 'get-vlan-report': { success: true, vlan_device_map: {} }, 'delete-vlan': { success: true,
        port_profile_deleted: false, port_profiles_kept: [{ profile: 'ACCESS_VLAN_<610>', reason: 'still used by 2 port(s) <x>' }] } });
    p.seed({ vlanProfiles: { V4: flat(610, VRR_VLAN, true) }, leakedSubnets: {} });
    await p.run('confirmDeleteVlan("V4")');
    await p.run('deleteVlan()');
    await settle();
    const html = p.modal().html;
    assert.ok(html.includes('<p style="color: #ffb74d;">Port profile ACCESS_VLAN_&lt;610&gt; was kept: ' +
        'still used by 2 port(s) &lt;x&gt;.</p>'), html);
    assert.ok(html.includes('can be deleted in VLAN Report under Port Profiles.'), html);
    assert.ok(!html.includes('Port profile also removed'), html);
});

test('delete: without a kept port profile the result reads as before', async () => {
    const p = open({ 'get-vlan-report': { success: true, vlan_device_map: {} }, 'delete-vlan': { success: true,
        port_profile_deleted: true, port_profile: 'ACCESS_VLAN_610' } });
    p.seed({ vlanProfiles: { V4: flat(610, VRR_VLAN, true) }, leakedSubnets: {} });
    await p.run('confirmDeleteVlan("V4")');
    await p.run('deleteVlan()');
    await settle();
    assert.ok(p.modal().html.includes('<p>Port profile also removed: ACCESS_VLAN_610</p>'));
    assert.ok(!p.modal().html.includes('was kept'));
});

test('edit: the ip a VRR VLAN keeps next to its VRR addresses is named, and only there', async () => {
    const withIp = { description: 'gpu', l2vni: 100120, ip: '10.15.120.251/24', vrr_vip: '10.15.120.254/24', vrf: 'blue' };
    const p = editDialog({ BOTH: { ...flat(120, withIp, true), ip: '10.15.120.251/24' }, V4: flat(610, VRR_VLAN, true),
        L2: flat(602, L2_VLAN, false) });
    await p.run('editVlan("BOTH")');
    const hint = p.element('edit-vlan-kept-ip-hint');
    assert.equal(hint.style.display, 'block');
    assert.match(hint.textContent, /^This VLAN also has ip 10\.15\.120\.251\/24, .* keeps it as it is; a VRR VIP outside its subnet is refused\./);
    for (const name of ['V4', 'L2']) {
        await p.run(`editVlan("${name}")`);
        assert.equal(hint.style.display, 'none', name);
        assert.equal(hint.textContent, '', name);
    }
});
