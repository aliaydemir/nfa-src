import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// VLAN Report page, run from the page's own script in a node vm: the Edit
// Port Profile dialog sends every entry of trunk_allowed_vlan_range back as it
// is written, the port profile flags are shown the way the role reads them
// (get-port-profiles hands a plain yes / no / on / off out as a boolean; a
// word in quotes arrives as text and is on), deleting a VLAN names a port
// profile that was kept, and the Edit VLAN dialog shows the description as it
// is stored and the ip a VRR VLAN has for a switch outside a pair.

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
// Edit Port Profile: trunk_allowed_vlan_range
// ---------------------------------------------------------------------------

const DROPDOWN_VLANS = { RACK: { vlans: { 603: {} } }, TENANT: { vlans: { 100: {}, 101: {} } } };
const ACCESS = { sw_port_mode: 'access', access_vlan: 603 };
const optionValues = select => select.options.map(o => o.value);

function portProfileDialog(portProfiles) {
    // a refused save keeps the dialog as it is
    const p = open({ 'update-port-profile': { success: false, error: 'not saved' } });
    p.seed({ portProfiles, vlanProfiles: DROPDOWN_VLANS });
    return p;
}

async function saveUnchangedPortProfile(profile) {
    const p = portProfileDialog({ P: profile });
    p.run('openEditPortProfileModal("P")');
    await p.run('savePortProfile()');
    return p;
}

test('port profile: every entry of trunk_allowed_vlan_range is sent back as it is written', async () => {
    // the role renders the value as it is, and it may hold several entries
    let p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_range: '100-103,600-605' });
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, ['100-103', '600-605']);
    assert.deepEqual(p.element('edit-pp-trunk-vlans').selectedOptions.map(o => o.textContent),
        ['100-103 (custom)', '600-605 (custom)']);
    p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_range: '60-250' });
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, ['60-250']);
    // an ID a VLAN profile has is the option the list already offers
    p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_range: '100, 600-605,600-605' });
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, [100, '600-605']);
    assert.deepEqual(optionValues(p.element('edit-pp-trunk-vlans')), ['100', '101', '603', '600-605']);
});

test('port profile: IDs separated by commas are all selected', async () => {
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_range: '100,200' });
    // the save is sent, not held back with "Please select at least one VLAN for trunk"
    assert.deepEqual(p.alerts, ['Error: not saved']);
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, [100, 200]);
});

test('port profile: a trunk_allowed_vlan_range that is one VLAN ID opens the dialog', async () => {
    // YAML reads "trunk_allowed_vlan_range: 100" as a number
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_range: 100 });
    assert.equal(p.visible('edit-port-profile-modal'), true);
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, [100]);
});

test('port profile: trunk_allowed_vlan_range is shown instead of the list it shadows', async () => {
    // swp_ports.j2 / bonding_ports.j2: all > range > list
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_range: '60-250',
        trunk_allowed_vlan_list: [101, 3010] });
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, ['60-250']);
});

test('port profile: a list without a range is sent back as before', async () => {
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_list: [100, '300-399', 3010] });
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, [100, '300-399', 3010]);
});

// ---------------------------------------------------------------------------
// Port profile flags as get-port-profiles hands them out
// ---------------------------------------------------------------------------

const STP_BOXES = ['edit-pp-stp-bpduguard', 'edit-pp-stp-portadminedge'];
const boxes = p => STP_BOXES.map(id => p.element(id).checked);
const stpFields = body => Object.fromEntries(Object.entries(body).filter(([key]) => key.startsWith('stp_')));

// The cells of one profile's row by column header, and the order of the rows
function portProfileTable(portProfiles) {
    const p = open();
    p.seed({ portProfiles });
    p.run('renderPortProfilesTable()');
    const html = p.element('port-profiles-content').innerHTML;
    const headers = [...html.matchAll(/<th[^>]*>([^<]*)<\/th>/g)].map(m => m[1]);
    const rows = html.split('<tr style="border-bottom: 1px solid #333;">').slice(1).map(row => {
        const cells = row.split(/<td[^>]*>/).slice(1).map(cell => cell.slice(0, cell.lastIndexOf('</td>')));
        return Object.fromEntries(headers.map((header, index) => [header, cells[index].trim()]));
    });
    return { rows, row: name => rows.find(r => r['PROFILE NAME'] === name) };
}
const CHECK = cell => cell.startsWith('<svg ');
const DASH = '<span style="color: #555;">-</span>';

// A flag written as a plain yes / on arrives as true and a plain no / off as
// false. Text is a word that was written in quotes: Ansible reads that as
// text too, and the role takes any text for on, also "no".
const ON = [true, 'yes', 'no', 'off', 'false'];
const OFF = [false, null, ''];

test('port profile: Allow All that is on for the role opens ticked and saves as Allow All', async () => {
    for (const stored of ON) {
        const p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_all: stored, description: 'up',
            trunk_allowed_vlan_list: [100, 101] });
        assert.equal(p.element('edit-pp-trunk-all').checked, true, String(stored));
        assert.equal(p.element('edit-pp-trunk-vlans-group').style.display, 'none');
        assert.deepEqual(p.alerts, ['Error: not saved'], String(stored));
        assert.deepEqual(p.posts('update-port-profile'), [{ original_name: 'P', profile_name: 'P', description: 'up',
            sw_port_mode: 'trunk', trunk_allowed_vlan_all: true }]);
    }
});

test('port profile: Allow All that is off for the role opens unticked with the VLAN list', async () => {
    for (const stored of OFF) {
        const p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_all: stored,
            trunk_allowed_vlan_list: [100, 101] });
        assert.equal(p.element('edit-pp-trunk-all').checked, false, String(stored));
        assert.equal(p.element('edit-pp-trunk-vlans-group').style.display, 'block');
        assert.equal('trunk_allowed_vlan_all' in p.posts('update-port-profile')[0], false);
        assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, [100, 101]);
    }
});

test('port profile: the STP boxes show what the role reads and an unchanged save posts none', async () => {
    const cases = [
        [{ ...ACCESS, stp_bpduguard: true, stp_portadminedge: true }, [true, true]],
        [{ ...ACCESS, stp_bpduguard: false, stp_portadminedge: false }, [false, false]],
        [{ ...ACCESS, stp_bpduguard: 'no', stp_portadminedge: false }, [true, false]],
        [{ ...ACCESS, stp_bpduguard: '', stp_portadminedge: 'off' }, [false, true]],
        [ACCESS, [false, false]],
    ];
    for (const [profile, expected] of cases) {
        const p = portProfileDialog({ P: profile });
        p.run('openEditPortProfileModal("P")');
        assert.deepEqual(boxes(p), expected, JSON.stringify(profile));
        // what the table shows for the same profile
        const row = portProfileTable({ P: profile }).row('P');
        assert.deepEqual([row['BPDU GUARD'], row['ADMIN EDGE']].map(CHECK), expected, JSON.stringify(profile));
        await p.run('savePortProfile()');
        assert.deepEqual(p.posts('update-port-profile'),
            [{ original_name: 'P', profile_name: 'P', description: '', sw_port_mode: 'access', access_vlan: 603 }]);
    }
});

test('port profile: a box changed against the stored value is posted', async () => {
    let p = portProfileDialog({ P: { ...ACCESS, stp_bpduguard: 'no', stp_portadminedge: false } });
    p.run('openEditPortProfileModal("P")');
    p.element('edit-pp-stp-bpduguard').checked = false;
    await p.run('savePortProfile()');
    assert.deepEqual(stpFields(p.posts('update-port-profile')[0]), { stp_bpduguard: false });

    p = portProfileDialog({ P: { ...ACCESS, stp_bpduguard: true, stp_portadminedge: false } });
    p.run('openEditPortProfileModal("P")');
    p.element('edit-pp-stp-portadminedge').checked = true;
    await p.run('savePortProfile()');
    assert.deepEqual(stpFields(p.posts('update-port-profile')[0]), { stp_portadminedge: true });
});

test('port profile table: the flags are shown as the role reads them', () => {
    const table = portProfileTable({
        ACC: { ...ACCESS, stp_bpduguard: false, stp_portadminedge: false, stp_portautoedgedisable: true },
        LIST: { sw_port_mode: 'trunk', trunk_allowed_vlan_all: false, trunk_allowed_vlan_list: [100, 101] },
        ALL_QUOTED: { sw_port_mode: 'trunk', trunk_allowed_vlan_all: 'no', trunk_allowed_vlan_list: [100],
            stp_portautoedge: 'off' },
    });
    // the profile that allows all VLANs is pinned to the top
    assert.deepEqual(table.rows.map(r => r['PROFILE NAME']), ['ALL_QUOTED', 'LIST', 'ACC']);
    // a quoted "no" renders vlan: all on the port, whatever the list says
    assert.equal(table.row('ALL_QUOTED')['VLAN(s)'], '<span style="color: #4fc3f7;">ALL</span>');
    assert.ok(CHECK(table.row('ALL_QUOTED')['AUTO EDGE']));
    assert.equal(table.row('LIST')['VLAN(s)'], '100, 101');
    assert.deepEqual([table.row('ACC')['BPDU GUARD'], table.row('ACC')['ADMIN EDGE']], [DASH, DASH]);
    assert.ok(table.row('ACC')['AUTO EDGE'].includes('title="auto-edge: disabled"'));
});

// ---------------------------------------------------------------------------
// Delete VLAN: a port profile that was kept is named
// ---------------------------------------------------------------------------

const VLANS = { V20: { vlans: { 20: { description: 'twenty', l2vni: 100020 } } } };
const DELETED = 'VLAN deleted successfully! Run Generate, then Deploy, to apply changes.';

async function deleteVlan(reply) {
    const p = open({ 'delete-vlan': reply,
        'get-vlan-report': { success: true, vlan_profiles: {}, vlan_device_map: {} },
        'get-all-leaked-subnets': { success: true, leaked_subnets: {} },
        'get-port-profiles': { success: true, port_profiles: {} } });
    p.seed({ vlanProfiles: VLANS, vlanDeviceMap: {}, leakedSubnets: {} });
    p.run('confirmDeleteVlan("V20")');
    await p.run('confirmDelete()');
    return p;
}

test('delete dialog: the note about the port profile says when it is kept', () => {
    // delete-vlan keeps a profile by its keys, not by its values: one whose
    // description or BPDU guard was changed is still what Create VLAN writes
    assert.ok(page.includes('The ACCESS_VLAN port profile that Create VLAN made for it is removed as well. ' +
        'One that a port still uses, that has other settings than Create VLAN writes, ' +
        'or whose VLAN ID is still defined elsewhere is kept.'));
    assert.equal(page.includes('that was edited'), false);
    assert.equal(page.includes('This will also remove the associated port profile'), false);
});

test('delete: a port profile that was kept is named with the reason', async () => {
    const p = await deleteVlan({ success: true, port_profile: 'ACCESS_VLAN_20', port_profile_deleted: false,
        port_profiles_kept: [{ profile: 'ACCESS_VLAN_20', reason: 'it is still used by 36 port(s)' }] });
    assert.deepEqual(p.posts('delete-vlan'), [{ profile_name: 'V20' }]);
    assert.deepEqual(p.alerts, [DELETED + '\nNote: Port profile ACCESS_VLAN_20 was kept: it is still used by 36 port(s). ' +
        'A port profile that is no longer needed can be deleted under Port Profiles.']);
});

test('delete: every kept port profile of a multi-VLAN profile is named', async () => {
    const p = await deleteVlan({ success: true, port_profile: 'ACCESS_VLAN_41', port_profile_deleted: true,
        port_profiles_kept: [
            { profile: 'ACCESS_VLAN_40', reason: 'it has settings Create VLAN does not write (stp_portadminedge)' },
            { profile: 'ACCESS_VLAN_42', reason: 'VLAN 42 is still defined by vlan_unique of rack1' }] });
    assert.deepEqual(p.alerts, [DELETED + '\nNote: ' +
        'Port profile ACCESS_VLAN_40 was kept: it has settings Create VLAN does not write (stp_portadminedge). ' +
        'Port profile ACCESS_VLAN_42 was kept: VLAN 42 is still defined by vlan_unique of rack1. ' +
        'A port profile that is no longer needed can be deleted under Port Profiles.']);
});

test('delete: the message is unchanged when no port profile was kept', async () => {
    let p = await deleteVlan({ success: true, port_profile: 'ACCESS_VLAN_20', port_profile_deleted: true });
    assert.deepEqual(p.alerts, [DELETED]);
    p = await deleteVlan({ success: true, port_profile: 'ACCESS_VLAN_20', port_profile_deleted: false, port_profiles_kept: [] });
    assert.deepEqual(p.alerts, [DELETED]);
});

// ---------------------------------------------------------------------------
// Edit VLAN: what is stored is what is shown
// ---------------------------------------------------------------------------

const EDIT_VLANS = {
    STANDALONE: { vrr: { state: true }, vlans: { 120: { description: 'lab-120', l2vni: 100120, ip: '192.0.2.251/24',
        vrr_vip: '192.0.2.254/24', vrr_vmac: '44:38:39:ff:01:20', vrf: 'lab' } } },
    PAIR: { vrr: { state: true }, vlans: { 130: { description: 'lab-130', vrr_vip: '198.51.100.1/24',
        even_ip: '198.51.100.2/24', odd_ip: '198.51.100.3/24', vrf: 'lab' } } },
    GATEWAY: { vlans: { 140: { description: 'lab-140', ip: '203.0.113.1/25', vrf: 'lab' } } },
    DASH: { vlans: { 150: { description: '-', l2vni: 100150 } } },
    NO_DESC: { vlans: { 160: { l2vni: 100160 } } },
    NUMBER: { vlans: { 170: { description: 170 } } },
};
const KEPT_IP_HINT = 'This VLAN also has ip 192.0.2.251/24, the address of a switch outside an MLAG / EVPN-MH pair. ' +
    'This form cannot edit it and keeps it as it is; a VRR VIP outside its subnet is refused. ' +
    'Change it in inventory/group_vars/all/vlan_profiles.yaml.';

async function editVlanDialog(name, updateReply = { success: false, error: 'not saved' }) {
    const p = open({ 'get-vrfs': { success: true, vrfs: ['default', 'lab'] }, 'update-vlan': updateReply,
        'get-vlan-report': { success: true, vlan_profiles: EDIT_VLANS, vlan_device_map: {} },
        'get-all-leaked-subnets': { success: true, leaked_subnets: {} },
        'get-port-profiles': { success: true, port_profiles: {} } });
    p.seed({ vlanProfiles: EDIT_VLANS, vlanDeviceMap: {}, leakedSubnets: {} });
    await p.run(`editVlan(${JSON.stringify(name)})`);
    return p;
}

test('edit VLAN: the ip a VRR VLAN has for a switch outside a pair is shown with the VRR fields', async () => {
    const p = await editVlanDialog('STANDALONE');
    const hint = p.element('edit-vlan-kept-ip-hint');
    assert.equal(hint.style.display, 'block');
    assert.equal(hint.textContent, KEPT_IP_HINT);
    // it has no field: the gateway field stays empty and the form posts the VRR addresses only
    assert.equal(p.element('edit-vlan-gateway-ip').value, '');
    await p.run('saveVlanEdit()');
    const post = p.posts('update-vlan')[0];
    assert.equal('gateway_ip' in post, false);
    assert.deepEqual([post.vrr_enabled, post.vrr_vip, post.even_ip, post.odd_ip], [true, '192.0.2.254/24', '', '']);
});

test('edit VLAN: the hint is in the block of the VRR fields, which unticking Enable VRR hides', () => {
    const vrrFields = page.slice(page.indexOf('<div id="edit-vrr-fields"'), page.indexOf('<!-- Leaking Section for Edit -->'));
    assert.ok(vrrFields.includes('id="edit-vlan-kept-ip-hint"'));
});

test('edit VLAN: a VLAN without such an ip shows no hint, also after one that has it', async () => {
    for (const name of ['PAIR', 'GATEWAY', 'NO_DESC']) {
        const p = await editVlanDialog('STANDALONE');
        await p.run(`editVlan(${JSON.stringify(name)})`);
        const hint = p.element('edit-vlan-kept-ip-hint');
        assert.deepEqual([hint.style.display, hint.textContent], ['none', ''], name);
    }
});

test('edit VLAN: the note update-vlan returns about that ip is shown after the save', async () => {
    const warning = 'VLAN 120 also has ip 192.0.2.251/24, the address of a switch outside an MLAG / EVPN-MH pair, ' +
        'which this form cannot edit; it was left unchanged. Edit it in inventory/group_vars/all/vlan_profiles.yaml.';
    const p = await editVlanDialog('STANDALONE', { success: true, warning });
    p.element('edit-vlan-vrr-vip').value = '192.0.2.253/24';
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.alerts, ['VLAN updated successfully! Run Generate, then Deploy, to apply changes.\nNote: ' + warning]);
});

test('edit VLAN: the form and the answer name the devices that a change reaches', async () => {
    const p = await editVlanDialog('GATEWAY', { success: true, devices: ['leaf-1', 'leaf-2'] });
    assert.equal(p.element('edit-vlan-devices').textContent, '');
    p.seed({ vlanDeviceMap: { GATEWAY: ['leaf-1', 'leaf-2'] } });
    await p.run('editVlan("GATEWAY")');
    assert.equal(p.element('edit-vlan-devices').textContent, 'A change here reaches all 2 devices with this VLAN: leaf-1, leaf-2.');
    await p.run('saveVlanEdit()');
    // A message with a line break stays until it is closed
    assert.deepEqual(p.alerts, ['VLAN updated successfully!\nRun Generate, then Deploy, to apply changes on 2 devices: leaf-1, leaf-2.']);
});

test('edit port profile: the answer names the devices, and a group file that has ports with it', async () => {
    const edited = { P: { description: 'up', sw_port_mode: 'access', access_vlan: 100 } };
    for (const [reply, alerts] of [[{ devices: ['leaf-1', 'leaf-2'] }, ['leaf-1, leaf-2']], [{ devices: ['leaf-1'], group_files: ['group_vars/a/ports.yaml'] }, ['leaf-1, the group of group_vars/a/ports.yaml']], [{ devices: [] }, []]]) {
        const p = open({ 'update-port-profile': { success: true, ...reply } });
        p.seed({ portProfiles: edited, vlanProfiles: { V: { vlans: { 100: {} } } } });
        await p.run('openEditPortProfileModal("P")');
        p.element('edit-pp-access-vlan').value = '100';
        await p.run('savePortProfile()');
        assert.deepEqual(p.alerts, alerts.map(names => `Port profile saved.\nRun Generate, then Deploy, to apply it on ${names}.`));
    }
});

test('edit VLAN: a save takes nothing from the form of another VLAN that is open when the answer comes', async () => {
    let p = null;
    p = await editVlanDialog('GATEWAY', () => {
        // GATEWAY closed and PAIR opened, with a leak that is not saved yet
        p.run('closeEditModal(); editingVlanName = "PAIR"');
        p.element('edit-vlan-original-name').value = 'PAIR';
        p.element('edit-vlan-leaking-enabled').checked = true;
        p.element('edit-vlan-leak-target-vrf').innerHTML = '<option value="blue" data-routemap="IMPORT_X">blue</option>';
        p.element('edit-modal').classList.add('visible');
        return { success: true };
    });
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.deepEqual(p.alerts, ['VLAN updated successfully! Run Generate, then Deploy, to apply changes.']);
    assert.ok(p.visible('edit-modal'));
});

test('edit VLAN: the description is shown as it is stored', async () => {
    // the table shows "-" for no description; a VLAN can be described by that text
    const cases = { DASH: '-', NO_DESC: '', NUMBER: '170', GATEWAY: 'lab-140' };
    for (const [name, shown] of Object.entries(cases)) {
        const p = await editVlanDialog(name);
        assert.equal(p.element('edit-vlan-description').value, shown, name);
        await p.run('saveVlanEdit()');
        assert.equal(p.posts('update-vlan')[0].description, shown, name);
    }
});
