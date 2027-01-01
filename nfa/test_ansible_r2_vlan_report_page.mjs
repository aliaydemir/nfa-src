import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// VLAN Report page, run from the page's own script in a node vm: the reused
// Edit VLAN and Edit Port Profile dialogs show the item being opened, a
// multi-VLAN profile is name-only, the port profile table and its dialog show
// the STP keys as the role renders them, a leak names every VRF it reaches
// (and only those that import from the VRF of the VLAN), and deleting a VLAN
// whose subnet is leaked says that the leak stays.

const page = fs.readFileSync(new URL('../html/vlan-report.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
// Like a browser, an id the page markup does not declare is null
const pageIds = new Set([...page.replace(/<script[\s\S]*?<\/script>/g, '').matchAll(/\bid="([^"]+)"/g)].map(m => m[1]));

const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, '&');
const attr = (attrs, name) => new RegExp(`\\b${name}="([^"]*)"`).exec(attrs)?.[1];

// Form controls as the page markup declares them: kind and, for a select, its static options
const controls = {};
for (const [, attrs] of page.matchAll(/<input\b([^>]*)>/g)) {
    if (attr(attrs, 'id')) controls[attr(attrs, 'id')] = { kind: attr(attrs, 'type') || 'text', on: /\bchecked\b/.test(attrs) };
}
for (const [, attrs, markup] of page.matchAll(/<select\b([^>]*)>([\s\S]*?)<\/select>/g)) {
    controls[attr(attrs, 'id')] = { kind: /\bmultiple\b/.test(attrs) ? 'multi-select' : 'select', markup };
}

class Element {
    constructor({ kind = 'text', markup = '', on = false } = {}) {
        this.kind = kind; this.options = []; this.style = {}; this.dataset = {}; this.textContent = '';
        this.disabled = false; this.html = ''; this.text = ''; this.on = on;
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
        if (markup) this.innerHTML = markup;
    }
    get isSelect() { return this.kind.endsWith('select'); }
    get checked() { return this.on; }
    set checked(state) { this.on = Boolean(state); }
    get innerHTML() { return this.html; }
    set innerHTML(html) {
        this.html = String(html);
        if (!this.isSelect) return;
        this.options = [...this.html.matchAll(/<option value="([^"]*)"(?: data-routemap="([^"]*)")?[^>]*>([^<]*)<\/option>/g)]
            .map(([, value, routemap, text]) => ({ value: decode(value), textContent: decode(text), selected: false,
                dataset: routemap === undefined ? {} : { routemap: decode(routemap) } }));
        // Like a browser, a single select shows its first option after its markup is replaced
        if (this.kind === 'select' && this.options.length) this.options[0].selected = true;
    }
    get value() { return this.isSelect ? (this.options.find(o => o.selected)?.value ?? '') : this.text; }
    set value(value) {
        const text = value === null || value === undefined ? '' : String(value);
        if (this.isSelect) {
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
    appendChild(option) { option.value = String(option.value); this.options.push(option); }
    reset() {}
    addEventListener() {}
}

const settle = () => new Promise(resolve => setImmediate(resolve));

// replies: action -> reply object, Error (the request fails) or function(call)
function open(replies = {}) {
    const elements = new Map(), alerts = [], calls = [];
    const element = id => {
        if (!pageIds.has(id)) return null;
        if (!elements.has(id)) elements.set(id, new Element(controls[id]));
        return elements.get(id);
    };
    const context = vm.createContext({
        console: { error() {}, log() {} },
        alert: text => alerts.push(String(text)),
        document: {
            getElementById: element, addEventListener() {},
            createElement: () => ({ value: '', textContent: '', selected: false, dataset: {} }),
            querySelectorAll: () => [],
        },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            const reply = typeof replies[call.action] === 'function' ? replies[call.action](call) : replies[call.action];
            if (reply instanceof Error) throw reply;
            return { json: async () => reply ?? { success: true } };
        },
    });
    vm.runInContext(script, context);
    const run = code => vm.runInContext(code, context);
    return {
        element, alerts, calls, run,
        posts: action => calls.filter(c => c.action === action).map(c => c.body),
        // Page state (top-level let) from plain data
        seed(state) {
            context.seedState = state;
            run(Object.keys(state).map(name => `${name} = seedState.${name};`).join(' '));
        },
        visible: id => element(id).classList.contains('visible'),
    };
}

// ---------------------------------------------------------------------------
// Edit VLAN: the dialog is filled from the VLAN being opened
// ---------------------------------------------------------------------------

const PROFILES = {
    V4: { vrr: { state: true }, vlans: { 610: { description: 'bmc', l2vni: 100610, vrf: 'mgt', vrr_vip: '198.51.100.1/24',
        even_ip: '198.51.100.2/24', odd_ip: '198.51.100.3/24', vrr_vmac: '44:38:39:ff:06:10' } } },
    SINGLE_IP: { vrr: { state: false }, vlans: { 2100: { description: 'wan', vrf: 'mgt', ip: '192.0.2.1/29' } } },
    L2_ONLY: { vlans: { 620: { description: 'l2', l2vni: 100620 } } },
    // two VLANs; the first one has an SVI
    TRANSIT: { vrr: { state: true }, vlans: {
        2001: { description: 'a', l2vni: 102001, vrf: 'mgt', vrr_vip: '203.0.113.1/29', even_ip: '203.0.113.2/29',
            odd_ip: '203.0.113.3/29', vrr_vmac: '44:38:39:ff:20:01' },
        2002: { description: 'b' } } },
};
const VRR_FIELDS = ['edit-vlan-vrr-vip', 'edit-vlan-even-ip', 'edit-vlan-odd-ip', 'edit-vlan-vrr-vmac'];
const values = (p, ids) => ids.map(id => p.element(id).value);

function editDialog(updateReply = { success: true }) {
    // the page reads the report again after a save
    const p = open({ 'get-vrfs': { success: true, vrfs: ['default', 'mgt'] }, 'update-vlan': updateReply,
        'get-vlan-report': { success: true, vlan_profiles: PROFILES, vlan_device_map: {} } });
    p.seed({ vlanProfiles: PROFILES });
    return p;
}

test('edit: a VLAN without an SVI opens without the VRR tick and addresses of the VLAN opened before', async () => {
    const p = editDialog();
    await p.run('editVlan("V4")');
    assert.deepEqual(values(p, VRR_FIELDS), ['198.51.100.1/24', '198.51.100.2/24', '198.51.100.3/24', '44:38:39:ff:06:10']);
    p.run('closeEditModal()');
    await p.run('editVlan("L2_ONLY")');
    assert.equal(p.element('edit-vlan-svi-enabled').checked, false);
    // the operator turns the SVI on: the fields that appear are those of a new SVI
    p.element('edit-vlan-svi-enabled').checked = true;
    p.run('toggleEditSviFields()');
    assert.equal(p.element('edit-vlan-vrr-enabled').checked, false);
    assert.equal(p.visible('edit-vrr-fields'), false);
    assert.equal(p.element('edit-single-ip-field').style.display, 'block');
    assert.deepEqual(values(p, ['edit-vlan-gateway-ip', ...VRR_FIELDS]), ['', '', '', '', '']);
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'L2_ONLY', profile_name: 'L2_ONLY', vlan_id: 620,
        description: 'l2', l2vni: 100620, svi_enabled: true, vrr_enabled: false, vrf: 'default', gateway_ip: '' }]);
});

test('edit: the hidden gateway and VRR fields do not keep the VLAN opened before', async () => {
    const p = editDialog();
    await p.run('editVlan("SINGLE_IP")');
    assert.equal(p.element('edit-vlan-gateway-ip').value, '192.0.2.1/29');
    await p.run('editVlan("V4")');
    assert.equal(p.element('edit-vlan-gateway-ip').value, '');
    assert.equal(p.visible('edit-vrr-fields'), true);
    assert.equal(p.element('edit-single-ip-field').style.display, 'none');
    await p.run('editVlan("SINGLE_IP")');
    assert.equal(p.element('edit-vlan-gateway-ip').value, '192.0.2.1/29');
    assert.equal(p.element('edit-vlan-vrr-enabled').checked, false);
    assert.deepEqual(values(p, VRR_FIELDS), ['', '', '', '']);
    assert.equal(p.visible('edit-vrr-fields'), false);
    assert.equal(p.element('edit-single-ip-field').style.display, 'block');
});

test('edit: an unchanged VLAN is still posted as it is stored', async () => {
    const p = editDialog();
    await p.run('editVlan("SINGLE_IP")');
    await p.run('editVlan("V4")');
    await p.run('saveVlanEdit()');
    await p.run('editVlan("SINGLE_IP")');
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [
        { original_name: 'V4', profile_name: 'V4', vlan_id: 610, description: 'bmc', l2vni: 100610, svi_enabled: true,
            vrr_enabled: true, vrf: 'mgt', vrr_vip: '198.51.100.1/24', even_ip: '198.51.100.2/24',
            odd_ip: '198.51.100.3/24', vrr_vmac: '44:38:39:ff:06:10' },
        { original_name: 'SINGLE_IP', profile_name: 'SINGLE_IP', vlan_id: 2100, description: 'wan', l2vni: null,
            svi_enabled: true, vrr_enabled: false, vrf: 'mgt', gateway_ip: '192.0.2.1/29' }]);
});

// ---------------------------------------------------------------------------
// Edit VLAN: a profile that holds several VLANs is name-only
// ---------------------------------------------------------------------------

const NAME_ONLY_HINT = 'This profile holds 2 VLANs (2001-2002). Only the profile name can be changed here; ' +
    'edit its VLANs in inventory/group_vars/all/vlan_profiles.yaml.';
const RENAME_ONLY_NOTE = 'Only the profile name was changed. RENAMED holds 2 VLANs; their description, L2VNI and SVI ' +
    'settings cannot be edited in this form and were left unchanged. Edit them in inventory/group_vars/all/vlan_profiles.yaml.';
const LOCKED = ['edit-vlan-description', 'edit-vlan-l2vni', 'edit-vlan-svi-enabled', 'edit-vlan-leaking-enabled',
    'edit-vlan-leak-target-vrf'];

test('a profile with several VLANs shows those that it has, and none between them', async () => {
    const p = editDialog();
    const shown = async ids => p.run(`getVlanDetails({ vlans: ${JSON.stringify(Object.fromEntries(ids.map(id => [id, {}])))} }).vlanId`);
    assert.equal(await shown([604, 601, 602]), '601-602, 604');     // "601-604" named VLAN 603 of another switch too
    assert.equal(await shown([4001, 100]), '100, 4001');
    assert.equal(await shown([10, 11, 12, 13]), '10-13');
    assert.equal(await shown([7]), '7');
});

test('edit: a multi-VLAN profile is name-only', async () => {
    const p = editDialog();
    await p.run('editVlan("TRANSIT")');
    for (const id of LOCKED) assert.equal(p.element(id).disabled, true, id);
    assert.equal(p.element('edit-vlan-profile-name').disabled, false);
    assert.equal(p.element('edit-vlan-profile-name').value, 'TRANSIT');
    // nothing of the first VLAN is offered
    assert.deepEqual(values(p, ['edit-vlan-id', 'edit-vlan-description', 'edit-vlan-l2vni', 'edit-vlan-gateway-ip',
        ...VRR_FIELDS]), ['', '', '', '', '', '', '', '']);
    assert.equal(p.element('edit-vlan-svi-enabled').checked, false);
    assert.equal(p.element('edit-vlan-leaking-enabled').checked, false);
    assert.equal(p.visible('edit-svi-fields'), false);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'block');
    assert.equal(p.element('edit-svi-locked-hint').textContent, NAME_ONLY_HINT);
    assert.equal(p.visible('edit-modal'), true);
});

test('edit: a rename-only save shows the backend note', async () => {
    const p = editDialog({ success: true, renamed: true, rename_only: true, warning: RENAME_ONLY_NOTE });
    await p.run('editVlan("TRANSIT")');
    p.element('edit-vlan-profile-name').value = 'RENAMED';
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'TRANSIT', profile_name: 'RENAMED', vlan_id: null,
        description: '', l2vni: null, svi_enabled: false, vrr_enabled: false }]);
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully! Run Generate, then Deploy, to apply changes.\nNote: ' + RENAME_ONLY_NOTE);
});

test('edit: the name-only lock is gone when a single-VLAN profile is opened next', async () => {
    const p = editDialog();
    await p.run('editVlan("TRANSIT")');
    await p.run('editVlan("V4")');
    for (const id of LOCKED) assert.equal(p.element(id).disabled, false, id);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'none');
    assert.equal(p.element('edit-svi-locked-hint').textContent, '');
    assert.deepEqual(values(p, ['edit-vlan-id', 'edit-vlan-description', 'edit-vlan-l2vni']), ['610', 'bmc', '100610']);
    assert.equal(p.element('edit-vlan-svi-enabled').checked, true);
    assert.equal(p.visible('edit-svi-fields'), true);
});

test('edit and delete: a refusal of the backend is shown and the dialog stays open', async () => {
    const svi = 'Cannot turn off the SVI of VLAN 610 (profile V4): interface vlan610 is still used by ' +
        'tor1 dhcp_relay[0] (vlan610). Take the SVI out of the DHCP entries first.';
    const used = 'Cannot delete VLAN profile V4: 1 device(s) would lose a VLAN they still use: ' +
        'tor1 (2 access port(s): swp1, bond1). Move the ports to another port profile first.';
    const p = open({ 'get-vrfs': { success: true, vrfs: ['default', 'mgt'] },
        'update-vlan': { success: false, error: svi, references: [] },
        'delete-vlan': { success: false, error: used, references: [] } });
    p.seed({ vlanProfiles: PROFILES, vlanDeviceMap: { V4: ['tor1'] } });
    await p.run('editVlan("V4")');
    p.element('edit-vlan-svi-enabled').checked = false;
    await p.run('saveVlanEdit()');
    assert.equal(p.posts('update-vlan')[0].svi_enabled, false);
    assert.equal(p.alerts.at(-1), 'Error: ' + svi);
    assert.equal(p.visible('edit-modal'), true);
    p.run('confirmDeleteVlan("V4")');
    await p.run('confirmDelete()');
    assert.equal(p.alerts.at(-1), 'Error: ' + used);
    assert.equal(p.visible('delete-modal'), true);
});

// ---------------------------------------------------------------------------
// Port profiles: the table and the Edit Port Profile dialog
// ---------------------------------------------------------------------------

const DROPDOWN_VLANS = { RACK: { vlans: { 603: {} } }, TENANT: { vlans: { 100: {}, 101: {} } } };
const ACCESS = { sw_port_mode: 'access', access_vlan: 603 };
const STP_BOXES = ['edit-pp-stp-bpduguard', 'edit-pp-stp-portadminedge'];
const boxes = p => STP_BOXES.map(id => p.element(id).checked);
const stpFields = body => Object.fromEntries(Object.entries(body).filter(([key]) => key.startsWith('stp_')));

function portProfileDialog(portProfiles) {
    // a refused save keeps the dialog as it is
    const p = open({ 'update-port-profile': { success: false, error: 'not saved' } });
    p.seed({ portProfiles, vlanProfiles: DROPDOWN_VLANS });
    return p;
}

// The cells of one profile's row by column header
function portProfileRow(portProfiles, name) {
    const p = open();
    p.seed({ portProfiles });
    p.run('renderPortProfilesTable()');
    const html = p.element('port-profiles-content').innerHTML;
    const headers = [...html.matchAll(/<th[^>]*>([^<]*)<\/th>/g)].map(m => m[1]);
    const row = html.split('<tr style="border-bottom: 1px solid #333;">').slice(1).find(r => r.includes(`>${name}</td>`));
    const cells = row.split(/<td[^>]*>/).slice(1).map(cell => cell.slice(0, cell.lastIndexOf('</td>')));
    return Object.fromEntries(headers.map((header, index) => [header, cells[index]]));
}

test('port profile table: AUTO EDGE shows what the role renders', () => {
    const profiles = {
        DISABLED: { ...ACCESS, stp_bpduguard: true, stp_portadminedge: true, stp_portautoedgedisable: true },
        ENABLED: { ...ACCESS, stp_portautoedge: true },
        // the role takes stp_portautoedge first
        BOTH: { ...ACCESS, stp_portautoedge: true, stp_portautoedgedisable: true },
        NEITHER: { ...ACCESS },
    };
    const disabled = portProfileRow(profiles, 'DISABLED');
    assert.equal(disabled['AUTO EDGE'], '<span style="color: #ffb74d; font-size: 11px;" title="auto-edge: disabled">OFF</span>');
    assert.ok(portProfileRow(profiles, 'ENABLED')['AUTO EDGE'].startsWith('<svg '));
    assert.ok(portProfileRow(profiles, 'BOTH')['AUTO EDGE'].startsWith('<svg '));
    assert.equal(portProfileRow(profiles, 'NEITHER')['AUTO EDGE'], '<span style="color: #555;">-</span>');
    // the neighbouring columns keep their meaning: a check is "enabled"
    assert.ok(disabled['BPDU GUARD'].startsWith('<svg ') && disabled['ADMIN EDGE'].startsWith('<svg '));
    const enabled = portProfileRow(profiles, 'ENABLED');
    assert.equal(enabled['BPDU GUARD'], '<span style="color: #555;">-</span>');
    assert.equal(enabled['ADMIN EDGE'], '<span style="color: #555;">-</span>');
});

test('port profile: the STP boxes show what is stored and an unchanged save posts none', async () => {
    const cases = [
        [{ ...ACCESS, stp_bpduguard: true }, [true, false]],
        [{ ...ACCESS }, [false, false]],
        [{ ...ACCESS, stp_bpduguard: false }, [false, false]],
        [{ ...ACCESS, stp_bpduguard: true, stp_portadminedge: false, stp_portautoedgedisable: false }, [true, false]],
        [{ ...ACCESS, stp_bpduguard: true, stp_portadminedge: true, stp_portautoedgedisable: true }, [true, true]],
    ];
    for (const [profile, expected] of cases) {
        const p = portProfileDialog({ P: profile });
        p.run('openEditPortProfileModal("P")');
        assert.deepEqual(boxes(p), expected, JSON.stringify(profile));
        // what the table shows for the same profile
        const row = portProfileRow({ P: profile }, 'P');
        assert.deepEqual([row['BPDU GUARD'], row['ADMIN EDGE']].map(cell => cell.startsWith('<svg ')), expected);
        await p.run('savePortProfile()');
        assert.deepEqual(p.posts('update-port-profile'),
            [{ original_name: 'P', profile_name: 'P', description: '', sw_port_mode: 'access', access_vlan: 603 }]);
    }
});

test('port profile: only the STP box the user changed is posted', async () => {
    let p = portProfileDialog({ P: { ...ACCESS, stp_bpduguard: true } });
    p.run('openEditPortProfileModal("P")');
    p.element('edit-pp-stp-portadminedge').checked = true;
    await p.run('savePortProfile()');
    assert.deepEqual(stpFields(p.posts('update-port-profile')[0]), { stp_portadminedge: true });

    p = portProfileDialog({ P: { ...ACCESS, stp_bpduguard: true, stp_portadminedge: true } });
    p.run('openEditPortProfileModal("P")');
    p.element('edit-pp-stp-bpduguard').checked = false;
    await p.run('savePortProfile()');
    assert.deepEqual(stpFields(p.posts('update-port-profile')[0]), { stp_bpduguard: false });

    // a description-only edit posts no STP field
    p = portProfileDialog({ P: { ...ACCESS, stp_bpduguard: true } });
    p.run('openEditPortProfileModal("P")');
    p.element('edit-pp-description').value = 'rack 7';
    await p.run('savePortProfile()');
    assert.deepEqual(p.posts('update-port-profile'),
        [{ original_name: 'P', profile_name: 'P', description: 'rack 7', sw_port_mode: 'access', access_vlan: 603 }]);
});

test('port profile: a trunk profile opens with its own STP boxes after an access profile', async () => {
    const p = portProfileDialog({
        A: { ...ACCESS, stp_bpduguard: true, stp_portadminedge: true },
        NOSTP: { ...ACCESS, stp_bpduguard: false, stp_portadminedge: false },
        T: { sw_port_mode: 'trunk', trunk_allowed_vlan_all: true, stp_bpduguard: true },
        T_BARE: { sw_port_mode: 'trunk', trunk_allowed_vlan_list: [100] },
    });
    p.run('openEditPortProfileModal("A")');
    p.run('openEditPortProfileModal("T")');
    assert.deepEqual(boxes(p), [true, false]);
    p.run('openEditPortProfileModal("A")');
    p.run('openEditPortProfileModal("T_BARE")');
    assert.deepEqual(boxes(p), [false, false]);
    p.run('openEditPortProfileModal("NOSTP")');
    p.run('openEditPortProfileModal("T")');
    assert.deepEqual(boxes(p), [true, false]);
    // switched to access in the dialog, the trunk keeps its own keys: no STP field is posted
    p.element('edit-pp-mode').value = 'access';
    p.run('toggleEditPortProfileMode()');
    p.element('edit-pp-access-vlan').value = '603';
    await p.run('savePortProfile()');
    assert.deepEqual(p.posts('update-port-profile'),
        [{ original_name: 'T', profile_name: 'T', description: '', sw_port_mode: 'access', access_vlan: 603 }]);
});

test('port profile: an access profile opens with Allow All VLANs unticked after a trunk-all profile', async () => {
    const p = portProfileDialog({ ALL: { sw_port_mode: 'trunk', trunk_allowed_vlan_all: true }, ACC: { ...ACCESS } });
    p.run('openEditPortProfileModal("ALL")');
    assert.equal(p.element('edit-pp-trunk-all').checked, true);
    assert.equal(p.element('edit-pp-trunk-vlans-group').style.display, 'none');
    p.run('closeEditPortProfileModal()');
    p.run('openEditPortProfileModal("ACC")');
    assert.equal(p.element('edit-pp-trunk-all').checked, false);
    assert.equal(p.element('edit-pp-trunk-vlans-group').style.display, 'block');
    // switched to trunk, the save asks for the VLANs instead of allowing all
    p.element('edit-pp-mode').value = 'trunk';
    p.run('toggleEditPortProfileMode()');
    await p.run('savePortProfile()');
    assert.deepEqual(p.alerts, ['Please select at least one VLAN for trunk']);
    assert.deepEqual(p.posts('update-port-profile'), []);
});

test('port profile: a trunk-all profile still opens and saves as Allow All', async () => {
    const p = portProfileDialog({ ACC: { ...ACCESS }, ALL: { sw_port_mode: 'trunk', trunk_allowed_vlan_all: true } });
    p.run('openEditPortProfileModal("ACC")');
    p.run('openEditPortProfileModal("ALL")');
    assert.equal(p.element('edit-pp-trunk-all').checked, true);
    assert.equal(p.element('edit-pp-trunk-vlans-group').style.display, 'none');
    await p.run('savePortProfile()');
    assert.deepEqual(p.posts('update-port-profile'), [{ original_name: 'ALL', profile_name: 'ALL', description: '',
        sw_port_mode: 'trunk', trunk_allowed_vlan_all: true }]);
});

test('port profile: an unchanged trunk posts a VLAN that two VLAN profiles define once', async () => {
    // the VLAN list has one option per VLAN profile, so VLAN 602 is offered twice
    const p = open({ 'update-port-profile': { success: false, error: 'not saved' } });
    p.seed({ portProfiles: { TRK: { sw_port_mode: 'trunk', trunk_allowed_vlan_list: [601, 602], trunk_untagged: 601 } },
        vlanProfiles: { TOR_601: { vlans: { 601: {} } }, TOR_602: { vlans: { 602: {} } }, LEAF_602: { vlans: { 602: {} } } } });
    p.run('openEditPortProfileModal("TRK")');
    assert.deepEqual(p.element('edit-pp-trunk-vlans').selectedOptions.map(o => o.value), ['601', '602', '602']);
    await p.run('savePortProfile()');
    assert.deepEqual(p.posts('update-port-profile'), [{ original_name: 'TRK', profile_name: 'TRK', description: '',
        sw_port_mode: 'trunk', native_vlan: 601, trunk_allowed_vlans: [601, 602] }]);
});

// ---------------------------------------------------------------------------
// Leaking: one entry per import route-map, every VRF it reaches is named
// ---------------------------------------------------------------------------

const TARGETS = { success: true, leaking_map: { exit: [
    { target_vrf: 'infra', route_map: 'IMPORT_X' }, { target_vrf: 'tenant1', route_map: 'IMPORT_X' },
    { target_vrf: 'oob', route_map: 'IMPORT_X' }, { target_vrf: 'mgmt-net', route_map: 'IMPORT_Y' }] } };
const SHARED_ENTRY = 'infra, tenant1, oob (all import through route-map IMPORT_X)';
const EXIT_VLAN = { V: { vrr: { state: false }, vlans: { 2000: { description: 'x', vrf: 'exit', ip: '10.99.100.1/29' } } } };
const SHARED_LEAK = { '10.99.100.0/29': { target_vrf: 'infra', target_vrfs: ['infra', 'oob', 'tenant1'], route_map: 'IMPORT_X' } };
const offered = select => select.options.map(o => [o.value, o.textContent, o.dataset.routemap]);

test('leak dialogs offer one entry per route-map and name every VRF behind it', async () => {
    for (const [vrfSelect, targetSelect, loader] of [
        ['vlan-vrf', 'vlan-leak-target-vrf', 'loadLeakingTargets()'],
        ['edit-vlan-vrf', 'edit-vlan-leak-target-vrf', 'loadEditLeakingTargets()']]) {
        const p = open({ 'get-leaking-targets': TARGETS });
        p.element(vrfSelect).innerHTML = '<option value="exit">exit</option>';
        await p.run(loader);
        assert.deepEqual(offered(p.element(targetSelect)), [
            ['', 'Select VRF...', undefined],
            ['infra, tenant1, oob', SHARED_ENTRY, 'IMPORT_X'],
            ['mgmt-net', 'mgmt-net', 'IMPORT_Y']], loader);
        // a source VRF nothing imports from keeps its message
        p.element(vrfSelect).innerHTML = '<option value="other">other</option>';
        await p.run(loader);
        assert.deepEqual(offered(p.element(targetSelect)), [['', 'No leaking configured for this VRF', undefined]], loader);
    }
    // both dialogs say so
    assert.ok(!page.includes('Subnet will be leaked to the selected VRF'));
    assert.equal(page.split('<div class="form-hint">Subnet will be leaked to every VRF named in the selected entry</div>').length - 1, 2);
});

test('leak dialogs escape the names they are given', async () => {
    const p = open({ 'get-leaking-targets': { success: true, leaking_map: { exit: [
        { target_vrf: 'a<b', route_map: 'R"1' }, { target_vrf: 'c&d', route_map: 'R"1' }] } } });
    p.element('vlan-vrf').innerHTML = '<option value="exit">exit</option>';
    await p.run('loadLeakingTargets()');
    assert.ok(p.element('vlan-leak-target-vrf').innerHTML.endsWith('<option value="a&lt;b, c&amp;d" data-routemap="R&quot;1">' +
        'a&lt;b, c&amp;d (all import through route-map R&quot;1)</option>'));
    assert.deepEqual(offered(p.element('vlan-leak-target-vrf'))[1], ['a<b, c&d', 'a<b, c&d (all import through route-map R"1)', 'R"1']);
});

test('report: Leak To names every VRF the leak reaches', () => {
    const badges = (p, names) => '<td>' + names.map(name =>
        `<span class="badge ${p.run(`getVrfBadgeClass(${JSON.stringify(name)})`)}">${name}</span>`).join(' ') + '</td>';
    const render = leakedSubnets => {
        const p = open();
        p.seed({ vlanProfiles: EXIT_VLAN, vlanDeviceMap: { V: ['edge-1'] }, hostVlans: [], leakedSubnets });
        p.run('renderTable()');
        return { p, html: p.element('content-area').innerHTML };
    };
    let { p, html } = render(SHARED_LEAK);
    assert.ok(html.includes(badges(p, ['infra', 'oob', 'tenant1'])), html);
    // a reply without target_vrfs still shows the one VRF it names
    ({ p, html } = render({ '10.99.100.0/29': { target_vrf: 'infra', route_map: 'IMPORT_X' } }));
    assert.ok(html.includes(badges(p, ['infra'])));
    assert.ok(!html.includes('>oob</span>'));
    ({ p, html } = render({}));
    assert.ok(!html.includes('>infra</span>'));
    // The prefix-list of each device is its own: whoever lacks the subnet is named
    ({ p, html } = render({ '10.99.100.0/29': { target_vrf: 'infra', route_map: 'IMPORT_X', not_on: ['edge-2', 'edge<3>'] } }));
    assert.match(html, />infra<\/span> <span style="color: #ffb74d;" title="No entry for this subnet in the prefix-list of edge-2, edge&lt;3&gt;">not on 2<\/span><\/td>/);
});

test('report: a multi-VLAN profile lists the leak targets of each VLAN in the expanded row', () => {
    const p = open();
    p.seed({ vlanProfiles: { M: { vlans: { 2000: EXIT_VLAN.V.vlans[2000], 2001: { description: 'y', vrf: 'exit', ip: '10.99.101.1/29' } } } },
        vlanDeviceMap: { M: [] }, hostVlans: [], leakedSubnets: SHARED_LEAK });
    p.run('renderTable()');
    const html = p.element('content-area').innerHTML;
    assert.ok(html.includes('>per VLAN</span>'));
    assert.equal(html.split('>tenant1</span>').length - 1, 1);
    assert.ok(html.includes('<span>Leak To -</span>'));
});

// Two BGP profiles share the route-map name IMPORT_X: infra imports from exit, tenant2 from storage
const SOURCED_LEAK = { '10.99.100.0/29': { target_vrf: 'infra', target_vrfs: ['infra', 'tenant2'],
    target_sources: { infra: ['exit'], tenant2: ['storage'] }, route_map: 'IMPORT_X' } };
const sourcedVlan = vlan => ({ V: { vrr: { state: false }, vlans: { 2000: { description: 'x', ip: '10.99.100.1/29', ...vlan } } } });

test('report: Leak To names only the VRFs that import from the VRF of the VLAN', () => {
    const leakCell = vlan => {
        const p = open();
        p.seed({ vlanProfiles: sourcedVlan(vlan), vlanDeviceMap: { V: ['edge-1'] }, hostVlans: [], leakedSubnets: SOURCED_LEAK });
        p.run('renderTable()');
        const badge = name => `<span class="badge ${p.run(`getVrfBadgeClass(${JSON.stringify(name)})`)}">${name}</span>`;
        // the Leak To cell follows the L2VNI cell and precedes the description
        const cell = /<td>-<\/td>\s*<td>(.*)<\/td>\s*<td style="color: #888;">x<\/td>/.exec(p.element('content-area').innerHTML)[1];
        return cell.replace(badge('infra'), 'infra').replace(badge('tenant2'), 'tenant2');
    };
    assert.equal(leakCell({ vrf: 'exit' }), 'infra');
    assert.equal(leakCell({ vrf: 'storage' }), 'tenant2');
    // no VRF imports from this one through the route-map: the entry leaks nothing of it
    assert.equal(leakCell({ vrf: 'other' }), '-');
    // an SVI without a vrf key is in the default VRF
    assert.equal(leakCell({}), '-');
});

test('edit: the leak box is ticked and locked only for a VLAN whose VRF a target imports from', async () => {
    const leakBox = async vrf => {
        const p = open({ 'get-vrfs': { success: true, vrfs: ['default', 'exit', 'other'] },
            'get-leaking-targets': { success: true, leaking_map: { exit: [{ target_vrf: 'infra', route_map: 'IMPORT_X' }] } } });
        p.seed({ vlanProfiles: sourcedVlan({ vrf }), leakedSubnets: SOURCED_LEAK });
        await p.run('editVlan("V")');
        await settle();
        return [p.element('edit-vlan-leaking-enabled').checked, p.element('edit-vlan-leaking-enabled').disabled,
            p.element('edit-leaking-locked-hint').style.display];
    };
    assert.deepEqual(await leakBox('exit'), [true, true, 'block']);
    // as the report shows it: the prefix-list entry leaks nothing of this VRF
    assert.deepEqual(await leakBox('other'), [false, false, 'none']);
});

test('edit: a leaked VLAN opens with the entry of its route-map selected and locked', async () => {
    const p = open({ 'get-vrfs': { success: true, vrfs: ['default', 'exit'] }, 'get-leaking-targets': TARGETS });
    p.seed({ vlanProfiles: EXIT_VLAN, leakedSubnets: SHARED_LEAK });
    await p.run('editVlan("V")');
    await settle();
    assert.equal(p.element('edit-vlan-leaking-enabled').checked, true);
    assert.equal(p.element('edit-vlan-leaking-enabled').disabled, true);
    assert.equal(p.element('edit-vlan-leak-target-vrf').disabled, true);
    const chosen = p.element('edit-vlan-leak-target-vrf').options.filter(o => o.selected && o.value);
    assert.deepEqual(chosen.map(o => [o.textContent, o.dataset.routemap]), [[SHARED_ENTRY, 'IMPORT_X']]);

    // Another description is no request for that leak: a device can lack it on purpose
    p.element('edit-vlan-description').value = 'another text';
    await p.run('saveVlanEdit()');
    await settle();
    assert.equal(p.posts('update-vlan')[0].description, 'another text');
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.ok(!p.alerts.join('').includes('eaking'), p.alerts.join(''));
});

test('port profile: a file that NFA may not read is named after a deletion', async () => {
    const note = 'NFA may not read group_vars/all/vault.yml. Look whether SERVER stands there.';
    for (const [reply, said] of [[{}, []], [{ warning: note }, ['Port profile deleted.\nNote: ' + note]]]) {
        const p = open({ 'delete-port-profile': { success: true, deleted: 'SERVER', ...reply } });
        await p.run('openDeletePortProfileModal("SERVER"); confirmDeletePortProfile()');
        await settle();
        assert.deepEqual(p.posts('delete-port-profile'), [{ profile_name: 'SERVER' }]);
        assert.deepEqual(p.alerts.slice(0, said.length || undefined), said);
    }
});

// ---------------------------------------------------------------------------
// Delete VLAN: the leak of its subnet stays and the page says so
// ---------------------------------------------------------------------------

const V4_LEAK = { '198.51.100.0/24': { target_vrf: 'blue', target_vrfs: ['blue', 'green'], route_map: 'IMPORT_X' } };
const DELETE_NOTE = 'Subnet 198.51.100.0/24 of this VLAN profile is leaked to blue, green (prefix-list IMPORT_X). ' +
    'Deleting the profile does not remove a leak. To remove it first, cancel and untick "Add Subnet to Leaking" ' +
    'for this VLAN in Fabric Config.';
// Fabric Config lists a VLAN for editing only on a device that carries it
const DELETE_NOTE_UNASSIGNED = 'Subnet 198.51.100.0/24 of this VLAN profile is leaked to blue, green (prefix-list IMPORT_X). ' +
    'Deleting the profile does not remove a leak. To remove it first, cancel, assign the profile to a device and untick ' +
    '"Add Subnet to Leaking" for this VLAN in Fabric Config; otherwise remove the entry from the device policies ' +
    'by hand after the delete.';
const DELETED = 'VLAN deleted successfully! Run Generate, then Deploy, to apply changes.';

function deleteDialog(leakedSubnets, vlanProfiles = PROFILES, vlanDeviceMap = { V4: ['tor1'] }) {
    const p = open({ 'delete-vlan': { success: true, port_profile: 'ACCESS_VLAN_610', port_profile_deleted: true },
        'get-vlan-report': { success: true, vlan_profiles: {}, vlan_device_map: {} },
        'get-all-leaked-subnets': { success: true, leaked_subnets: leakedSubnets },
        'get-port-profiles': { success: true, port_profiles: {} } });
    p.seed({ vlanProfiles, vlanDeviceMap, leakedSubnets });
    return p;
}

test('delete: a leaked subnet is named before and after the delete, and nothing else is posted', async () => {
    const p = deleteDialog(V4_LEAK);
    p.run('confirmDeleteVlan("V4")');
    assert.equal(p.element('delete-vlan-leak-note').style.display, 'block');
    assert.equal(p.element('delete-vlan-leak-note').textContent, DELETE_NOTE);
    await p.run('confirmDelete()');
    assert.deepEqual(p.posts('delete-vlan'), [{ profile_name: 'V4' }]);
    assert.deepEqual(p.posts('remove-subnet-leak'), []);
    assert.deepEqual(p.alerts, [DELETED + '\nNote: leaking was not removed. Subnet 198.51.100.0/24 is still in ' +
        'prefix-list IMPORT_X (leaked to blue, green). Remove such an entry from the device policies by hand, ' +
        'or it applies again when the subnet is reused.']);
    assert.equal(p.visible('delete-modal'), false);
});

test('delete: a leaked profile no device carries is not sent to Fabric Config alone', async () => {
    for (const vlanDeviceMap of [{}, { V4: [] }]) {
        const p = deleteDialog(V4_LEAK, PROFILES, vlanDeviceMap);
        p.run('confirmDeleteVlan("V4")');
        assert.equal(p.element('delete-vlan-leak-note').style.display, 'block');
        assert.equal(p.element('delete-vlan-leak-note').textContent, DELETE_NOTE_UNASSIGNED);
    }
});

test('delete: the note and the result name only the VRFs that import from the VRF of the VLAN', async () => {
    let p = deleteDialog(SOURCED_LEAK, sourcedVlan({ vrf: 'exit' }), { V: ['edge-1'] });
    p.run('confirmDeleteVlan("V")');
    assert.ok(p.element('delete-vlan-leak-note').textContent.startsWith(
        'Subnet 10.99.100.0/29 of this VLAN profile is leaked to infra (prefix-list IMPORT_X). '));
    await p.run('confirmDelete()');
    assert.ok(p.alerts.at(-1).includes('Subnet 10.99.100.0/29 is still in prefix-list IMPORT_X (leaked to infra).'));
    // nothing imports from the VRF of this VLAN: no leak to speak of
    p = deleteDialog(SOURCED_LEAK, sourcedVlan({ vrf: 'other' }), { V: ['edge-1'] });
    p.run('confirmDeleteVlan("V")');
    assert.equal(p.element('delete-vlan-leak-note').style.display, 'none');
    await p.run('confirmDelete()');
    assert.deepEqual(p.alerts, [DELETED]);
});

test('delete: a VLAN without a leak reads as before', async () => {
    const p = deleteDialog(V4_LEAK);
    // opened for the leaked VLAN first: the note does not stay for the next one
    p.run('confirmDeleteVlan("V4")');
    p.run('closeDeleteModal()');
    for (const name of ['L2_ONLY', 'SINGLE_IP']) {
        p.run(`confirmDeleteVlan("${name}")`);
        assert.equal(p.element('delete-vlan-leak-note').style.display, 'none', name);
        assert.equal(p.element('delete-vlan-leak-note').textContent, '', name);
    }
    await p.run('confirmDelete()');
    assert.deepEqual(p.alerts, [DELETED]);
});

test('delete: a leak reply without target_vrfs and a leaked VLAN of a multi-VLAN profile are named', async () => {
    let p = deleteDialog({ '198.51.100.0/24': { target_vrf: 'blue', route_map: 'IMPORT_X' } });
    p.run('confirmDeleteVlan("V4")');
    assert.ok(p.element('delete-vlan-leak-note').textContent.startsWith(
        'Subnet 198.51.100.0/24 of this VLAN profile is leaked to blue (prefix-list IMPORT_X). '));
    p = deleteDialog({ '203.0.113.0/29': { target_vrf: 'blue', target_vrfs: ['blue'], route_map: 'IMPORT_X' } });
    p.run('confirmDeleteVlan("TRANSIT")');
    assert.ok(p.element('delete-vlan-leak-note').textContent.startsWith(
        'Subnet 203.0.113.0/29 of this VLAN profile is leaked to blue (prefix-list IMPORT_X). '));
    await p.run('confirmDelete()');
    assert.ok(p.alerts.at(-1).includes('Subnet 203.0.113.0/29 is still in prefix-list IMPORT_X (leaked to blue).'));
});
