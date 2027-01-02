import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// VLAN Report page: the Create / Edit VLAN dialogs, the Edit Port Profile
// dialog and the report table, run from the page's own script in a node vm.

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
    if (attr(attrs, 'id')) controls[attr(attrs, 'id')] = { kind: attr(attrs, 'type') || 'text' };
}
for (const [, attrs, markup] of page.matchAll(/<select\b([^>]*)>([\s\S]*?)<\/select>/g)) {
    controls[attr(attrs, 'id')] = { kind: /\bmultiple\b/.test(attrs) ? 'multi-select' : 'select', markup };
}

class Element {
    constructor({ kind = 'text', markup = '' } = {}) {
        this.kind = kind; this.options = []; this.style = {}; this.dataset = {}; this.textContent = '';
        this.disabled = false; this.html = ''; this.text = ''; this.on = false;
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

// replies: action -> reply object, Error (the request fails) or function(call)
function open(replies = {}) {
    const elements = new Map(), alerts = [], calls = [];
    let checkedDevices = [];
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
            querySelectorAll: selector => selector.includes(':checked') ? checkedDevices.map(value => ({ value })) : [],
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
        set(id, props) { return Object.assign(element(id), props); },
        // A select whose only option is the chosen value
        choose(id, value, routemap) {
            element(id).innerHTML = `<option value="${value}"${routemap ? ` data-routemap="${routemap}"` : ''}>${value}</option>`;
        },
        checkDevices(names) { checkedDevices = names; },
    };
}

const optionValues = select => select.options.map(o => o.value);

test('the page declares every element the dialogs fill', () => {
    for (const id of ['edit-svi-locked-hint', 'edit-leaking-locked-hint', 'delete-vlan-leak-note']) {
        assert.ok(pageIds.has(id), `vlan-report.html has no element with id="${id}"`);
    }
});

// ---------------------------------------------------------------------------
// VRF list of the Create VLAN dialog
// ---------------------------------------------------------------------------

const OLD_VRF_VLAN = { VLAN_OLD: { vlans: { 100: { description: 'old', l2vni: 100100, vrf: 'retired' } } } };

test('create dialog offers only VRFs a device defines, the edit dialog keeps the VLAN its VRF', async () => {
    const p = open({ 'get-vrfs': { success: true, vrfs: ['blue', 'default', 'dmz', 'retired'], undefined_vrfs: ['retired'] } });
    p.seed({ vlanProfiles: OLD_VRF_VLAN });
    await p.run('loadVrfs()');
    assert.deepEqual(optionValues(p.element('vlan-vrf')), ['blue', 'default', 'dmz']);
    await p.run('editVlan("VLAN_OLD")');
    assert.deepEqual(optionValues(p.element('edit-vlan-vrf')), ['blue', 'default', 'dmz', 'retired']);
    assert.equal(p.element('edit-vlan-vrf').value, 'retired');
});

test('a get-vrfs reply without undefined_vrfs lists every VRF', async () => {
    const p = open({ 'get-vrfs': { success: true, vrfs: ['blue', 'default', 'dmz', 'retired'] } });
    await p.run('loadVrfs()');
    assert.deepEqual(optionValues(p.element('vlan-vrf')), ['blue', 'default', 'dmz', 'retired']);
});

// ---------------------------------------------------------------------------
// Create VLAN: device assignment and leaking results
// ---------------------------------------------------------------------------

const NO_PREFIX_LIST = { success: false, devices_updated: [], count: 0,
    error: 'No device has a prefix-list named IMPORT_X, so subnet 10.33.0.0/24 was not leaked.' };

async function createVlan(replies, { gateway = '10.33.0.1/24', leak = true, target = 'blue', devices = ['edge-1'] } = {}) {
    const p = open(replies);
    p.checkDevices(devices);
    p.set('vlan-description', { value: 'test' });
    p.set('vlan-id', { value: '330' });
    p.set('vlan-profile-name', { value: 'VLAN_330' });
    p.set('vlan-svi-enabled', { checked: true });
    p.choose('vlan-vrf', 'red');
    p.set('vlan-gateway-ip', { value: gateway });
    p.set('vlan-leaking-enabled', { checked: leak });
    if (target) p.choose('vlan-leak-target-vrf', target, 'IMPORT_X');
    else p.element('vlan-leak-target-vrf').innerHTML = '<option value="">Select VRF...</option>';
    await p.run('createVlan()');
    return p;
}

test('create: a device that refuses the VLAN is named with the reason', async () => {
    const p = await createVlan({ 'assign-vlans': { success: false, results: [{ device: 'edge-1', success: false, error: 'X' }] } }, { leak: false });
    assert.deepEqual(p.posts('assign-vlans'), [{ devices: ['edge-1'], vlans: ['VLAN_330'] }]);
    assert.ok(p.alerts.at(-1).startsWith('VLAN created successfully!\nFailed to assign on: edge-1 (X)'), p.alerts.at(-1));
});

test('create: the button counts the switches, and leaving the page is asked about until the last one', async () => {
    // 460 switches took six minutes behind "Assigning to devices...", and
    // whoever opened another page meanwhile ended it half way
    const seen = [];
    let p;
    const assign = call => {
        const names = call.body.devices;
        seen.push([names.length, p.element('btn-create').textContent, p.run('typeof onbeforeunload')]);
        if (names[0] === 'edge-51') return { success: false, error: 'Another deploy is running' };   // as a whole
        return { success: false, results: names.map(device => device === 'edge-7' ? { device, success: false, error: 'no VRF' } : { device, success: true }) };
    };
    p = open({ 'assign-vlans': assign });
    const names = Array.from({ length: 120 }, (_, i) => `edge-${i + 1}`);
    const result = await p.run(`assignToDevices(${JSON.stringify(names)}, "VLAN_330", document.getElementById("btn-create"))`);
    assert.deepEqual(seen, [[50, 'Assigning 1 to 50 of 120...', 'function'], [50, 'Assigning 51 to 100 of 120...', 'function'],
        [20, 'Assigning 101 to 120 of 120...', 'function']]);
    assert.deepEqual([result.assignedCount, result.failedDevices.length, ...result.failedDevices.slice(0, 2)],
        [69, 51, 'edge-7 (no VRF)', 'edge-51 (Another deploy is running)']);
    assert.equal(p.run('onbeforeunload'), null);
});

test('create: fifty switches that found the project locked are sent again', async () => {
    // Somebody else saved in that second, and fifty switches were left out. The page cannot assign a VLAN that exists.
    const names = Array.from({ length: 120 }, (_, i) => `edge-${i + 1}`);
    for (const [locked, assigned] of [[99, 120], [Infinity, 50]]) {
        let left = locked;
        const p = open({ 'assign-vlans': call => call.body.devices[0] !== 'edge-1' && left-- > 0
            ? { success: false, locked: true, error: 'Another operation is in progress' }
            : { success: true, results: call.body.devices.map(device => ({ device, success: true })) } }), waits = [];
        p.run('setTimeout = done => done()');
        Object.defineProperty(p.element('btn-create'), 'textContent', { get: () => waits.at(-1), set: text => waits.push(text) });
        const result = await p.run(`assignToDevices(${JSON.stringify(names)}, "VLAN_330", document.getElementById("btn-create"))`);
        assert.equal(result.assignedCount, assigned);
        assert.equal(p.posts('assign-vlans').length, assigned === 120 ? 102 : 153);    // five minutes at the most
        assert.ok(waits.includes('Waiting for another job, 50 of 120 done...'));
        assert.equal(p.run('onbeforeunload'), null);
    }
});

// Another job holds the project, and the wait for it can take minutes.
async function createWhileLocked(times, meanwhile) {
    const p = open({ 'assign-vlans': call => times-- > 0
        ? { success: false, locked: true, error: 'Another operation is in progress' }
        : { success: true, results: call.body.devices.map(device => ({ device, success: true })) } });
    p.element('create-modal').classList.add('visible');
    p.checkDevices(['edge-1', 'edge-2']);
    for (const [id, value] of [['vlan-description', 'test'], ['vlan-id', '330'], ['vlan-gateway-ip', '10.33.0.1/24']]) p.set(id, { value });
    for (const id of ['vlan-svi-enabled', 'vlan-leaking-enabled']) p.set(id, { checked: true });
    p.choose('vlan-vrf', 'red');
    p.choose('vlan-leak-target-vrf', 'blue', 'IMPORT_X');
    p.run('setTimeout = done => { meanwhile(); done(); }; var meanwhile = () => {};');
    p.run('(given => { meanwhile = given; })')(() => meanwhile(p));
    await p.run('createVlan()');
    return p;
}
const isOpen = p => p.element('create-modal').classList.contains('visible');

test('create: closing the dialog while it waits for another job ends the job', async () => {
    // It went away, and the VLAN came to the switches minutes later.
    const p = await createWhileLocked(Infinity, page => { page.run('closeCreateModal()'); assert.ok(isOpen(page)); });
    assert.deepEqual([p.posts('assign-vlans').length, p.posts('add-subnet-leak').length, isOpen(p)], [1, 0, false]);
    assert.equal(p.alerts.at(-1), 'VLAN created successfully!\nFailed to assign on: edge-1 (stopped), edge-2 (stopped)' +
        '\nWarning: Leaking was NOT configured: stopped.\nRun Generate, then Deploy, to apply changes.');
    p.element('create-modal').classList.add('visible');
    p.run('closeCreateModal()');
    assert.equal(isOpen(p), false);
});

test('create: the button is the next VLAN\'s while the report of the first one loads', async () => {
    // It was enabled again, and Cancel only hid the dialog of a job that ran on.
    for (const range of [false, true]) {
        const p = open({ 'bulk-create-vlans': { success: true, created_vlans: [330, 331] } });
        for (const [id, value] of [['vlan-description', 'test'], ['vlan-id', '330'], ['vlan-start-id', '330'], ['vlan-end-id', '331']]) p.set(id, { value });
        p.set('vlan-range-mode', { checked: range });
        p.run(`loadData = async () => { const next = document.getElementById("btn-create");
            before = [next.disabled, next.textContent]; next.disabled = true; next.textContent = "Assigning 1 to 50 of 90..."; }; var before;`);
        await p.run('createVlan()');
        assert.deepEqual([...p.run('before')], [false, range ? 'Create VLANs' : 'Create VLAN']);
        assert.deepEqual([p.element('btn-create').disabled, p.element('btn-create').textContent], [true, 'Assigning 1 to 50 of 90...']);
    }
});

test('create: what the form said when the job began counts, not what is typed during the wait', async () => {
    const p = await createWhileLocked(1, page => {
        page.set('vlan-gateway-ip', { value: '10.44.0.1/24' });
        page.set('vlan-leaking-enabled', { checked: false });
        page.checkDevices(['edge-9']);
    });
    assert.deepEqual(p.posts('assign-vlans').at(-1).devices, ['edge-1', 'edge-2']);
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.33.0.0/24', route_map: 'IMPORT_X' }]);
});

test('create: a refused leak is shown, not dropped', async () => {
    const p = await createVlan({ 'add-subnet-leak': NO_PREFIX_LIST });
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.33.0.0/24', route_map: 'IMPORT_X' }]);
    assert.equal(p.alerts.at(-1), 'VLAN created and assigned to 1 device(s)!\n' +
        'Warning: Leaking was NOT configured: ' + NO_PREFIX_LIST.error + '\nRun Generate, then Deploy, to apply changes.');
});

test('create: a leak refused as already leaked elsewhere is shown', async () => {
    const error = 'Subnet 10.33.0.0/24 is already leaked to green via prefix-list IMPORT_Y';
    const p = await createVlan({ 'add-subnet-leak': { success: false, error, devices_updated: [] } }, { devices: [] });
    assert.equal(p.alerts.at(-1), 'VLAN created successfully!\nWarning: Leaking was NOT configured: ' + error +
        '\nRun Generate, then Deploy, to apply changes.');
});

test('create: a leak request that fails is shown', async () => {
    const p = await createVlan({ 'add-subnet-leak': new Error('Failed to fetch') }, { devices: [] });
    assert.equal(p.alerts.at(-1), 'VLAN created successfully!\n' +
        'Warning: Leaking was NOT configured: Failed to fetch\nRun Generate, then Deploy, to apply changes.');
});

test('create: messages without a leak problem read as before', async () => {
    let p = await createVlan({ 'add-subnet-leak': { success: true, devices_updated: ['edge-1', 'edge-2'], count: 2 } });
    assert.equal(p.alerts.at(-1),
        'VLAN created and assigned to 1 device(s)! Leaking configured on 2 device(s). Run Generate, then Deploy, to apply changes.');
    // One of the devices that import has no such prefix-list
    p = await createVlan({ 'add-subnet-leak': { success: true, devices_updated: ['edge-1'], count: 1, not_on: 'Not leaked on edge-2: why.' } });
    assert.equal(p.alerts.at(-1), 'VLAN created and assigned to 1 device(s)! Leaking configured on 1 device(s).\nWarning: Not leaked on edge-2: why. ' +
        'Run Generate, then Deploy, to apply changes.');
    // count 0 with success: the subnet is already in the prefix-list
    p = await createVlan({ 'add-subnet-leak': { success: true, devices_updated: [], count: 0, already_present: ['edge-1'] } });
    assert.equal(p.alerts.at(-1), 'VLAN created and assigned to 1 device(s)! Run Generate, then Deploy, to apply changes.');
    p = await createVlan({ 'add-subnet-leak': NO_PREFIX_LIST }, { leak: false, devices: [] });
    assert.equal(p.alerts.at(-1), 'VLAN created successfully! Run Generate, then Deploy, to apply changes.');
    assert.deepEqual(p.posts('add-subnet-leak'), []);
});

test('create: a ticked leak that is never attempted is reported', async () => {
    let p = await createVlan({}, { target: '', devices: [] });
    assert.equal(p.alerts.at(-1), 'VLAN created successfully!\n' +
        'Warning: Leaking was NOT configured: no target VRF was selected.\nRun Generate, then Deploy, to apply changes.');
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    p = await createVlan({}, { gateway: '10.33.0.1', devices: [] });
    assert.equal(p.alerts.at(-1), 'VLAN created successfully!\n' +
        'Warning: Leaking was NOT configured: the SVI address is missing or has no /prefix length.\n' +
        'Run Generate, then Deploy, to apply changes.');
    assert.deepEqual(p.posts('add-subnet-leak'), []);
});

// ---------------------------------------------------------------------------
// Edit VLAN: leaking results
// ---------------------------------------------------------------------------

const LEAK = { target_vrf: 'blue', target_vrfs: ['blue'], target_sources: { blue: ['red'] }, route_map: 'IMPORT_X' };

async function saveEditedLeak(leakReply, { locked = false, target = 'blue', leaked = null, removed = {}, form = {} } = {}) {
    const p = open({ 'add-subnet-leak': leakReply, 'remove-subnet-leak': { success: true, ...removed } });
    if (leaked) p.seed({ vlanProfiles: { VLAN_330: { vlans: { 330: { vrf: 'red', ip: '10.33.0.1/24' } } } }, leakedSubnets: { '10.33.0.0/24': leaked } });
    p.set('edit-vlan-original-name', { value: 'VLAN_330' });
    p.set('edit-vlan-profile-name', { value: 'VLAN_330' });
    p.set('edit-vlan-id', { value: '330' });
    p.set('edit-vlan-svi-enabled', { checked: true });
    p.choose('edit-vlan-vrf', 'red');
    p.set('edit-vlan-gateway-ip', { value: '10.33.0.1/24' });
    p.set('edit-vlan-leaking-enabled', { checked: true, disabled: locked });
    if (target) p.choose('edit-vlan-leak-target-vrf', target, 'IMPORT_X');
    else p.element('edit-vlan-leak-target-vrf').innerHTML = '<option value="">No leaking configured for this VRF</option>';
    for (const [id, props] of Object.entries(form)) p.set(id, props);
    await p.run('saveVlanEdit()');
    return p;
}

test('edit: a refused leak is shown, a confirmed one reads as before', async () => {
    let p = await saveEditedLeak(NO_PREFIX_LIST);
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully!\nWarning: Leaking was NOT configured: ' +
        NO_PREFIX_LIST.error + '\nRun Generate, then Deploy, to apply changes.');
    p = await saveEditedLeak({ success: true, devices_updated: ['edge-1'], count: 1 });
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully! Leaking configured on 1 device(s). Run Generate, then Deploy, to apply changes.');
    p = await saveEditedLeak(NO_PREFIX_LIST, { target: '' });
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully!\n' +
        'Warning: Leaking was NOT configured: no target VRF was selected.\nRun Generate, then Deploy, to apply changes.');
});

test('edit: saving an already leaked VLAN stays quiet', async () => {
    // A device can lack the leak on purpose: it is not asked for again
    for (const target of ['blue', '']) {
        const p = await saveEditedLeak(NO_PREFIX_LIST, { locked: true, target, leaked: LEAK });
        assert.equal(p.alerts.at(-1), 'VLAN updated successfully! Run Generate, then Deploy, to apply changes.');
        assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[], []]);
    }
});

test('edit: the leak of a VLAN goes with its subnet, on the devices that have it', async () => {
    const old = { subnet: '10.33.0.0/24', route_map: 'IMPORT_X' };
    const removed = { count: 2, devices_updated: ['edge-1', 'edge-2'] };
    let p = await saveEditedLeak({ success: true, count: 2 }, { locked: true, leaked: LEAK, removed, form: { 'edit-vlan-gateway-ip': { value: '10.44.0.1/24' } } });
    assert.deepEqual(p.posts('remove-subnet-leak'), [old]);
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.44.0.0/24', route_map: 'IMPORT_X', devices: ['edge-1', 'edge-2'] }]);
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully! The leak of 10.33.0.0/24 was removed. Leaking configured on 2 device(s). ' +
        'Run Generate, then Deploy, to apply changes.');
    // The route-map imports from the VRF the VLAN was in: with another one, or without an SVI, the leak ends
    for (const change of [{ 'edit-vlan-vrf': { innerHTML: '<option value="green">green</option>' } }, { 'edit-vlan-svi-enabled': { checked: false } }]) {
        p = await saveEditedLeak(NO_PREFIX_LIST, { locked: true, leaked: LEAK, removed, form: change });
        assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[old], []]);
        assert.equal(p.alerts.at(-1), 'VLAN updated successfully! The leak of 10.33.0.0/24 was removed. Run Generate, then Deploy, to apply changes.');
    }
    // The lists have the new subnet already: after "was removed" the leak seemed to be gone
    p = await saveEditedLeak({ success: true, count: 0, already_present: ['edge-1', 'edge-2'] }, { locked: true, leaked: LEAK, removed, form: { 'edit-vlan-gateway-ip': { value: '10.44.0.1/24' } } });
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully! The leak of 10.33.0.0/24 was removed. 10.44.0.0/24 is leaked already on 2 device(s). ' +
        'Run Generate, then Deploy, to apply changes.');
    // Unless a VRF with services for all of them imports from the new one as well: "already leaked" stays true
    const shared = { ...LEAK, target_vrfs: ['blue', 'grey'], target_sources: { blue: ['red', 'green'], grey: ['red'] } };
    const green = { 'edit-vlan-vrf': { innerHTML: '<option value="green">green</option>' } };
    p = await saveEditedLeak({ success: true, count: 2 }, { locked: true, leaked: shared, removed, form: green });
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[], []]);
    p = await saveEditedLeak({ success: true, count: 2 }, { locked: true, leaked: shared, removed, form: { ...green, 'edit-vlan-gateway-ip': { value: '10.44.0.1/24' } } });
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[old], [{ subnet: '10.44.0.0/24', route_map: 'IMPORT_X', devices: ['edge-1', 'edge-2'] }]]);
    // Only the file of a group has it: the new subnet went to the one leaf with a list of its own, which lacked the leak on purpose
    const still = '10.33.0.0/24 is still in the prefix-list IMPORT_X of edge-1, which comes from group_vars/edge.yaml.';
    p = await saveEditedLeak({ success: true, count: 1 }, { locked: true, leaked: LEAK, removed: { count: 0, devices_updated: [], still_in: still }, form: { 'edit-vlan-gateway-ip': { value: '10.44.0.1/24' } } });
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[old], []]);
    assert.ok(p.alerts.at(-1).includes(`\nWarning: ${still} Add 10.44.0.0/24 there as well.`), p.alerts.at(-1));
    // An entry that cannot be removed is said
    p = await saveEditedLeak(NO_PREFIX_LIST, { locked: true, leaked: LEAK, removed: { success: false, error: 'disk full' }, form: { 'edit-vlan-gateway-ip': { value: '10.44.0.1/24' } } });
    assert.ok(p.alerts.at(-1).includes('\nWarning: Leaking was NOT configured: the leak of 10.33.0.0/24 could not be removed: disk full\n'), p.alerts.at(-1));
});

test('edit: the locked leak hint says where a leak can be removed', () => {
    assert.ok(page.includes('id="edit-leaking-locked-hint" style="display: none;">' +
        'This subnet is already leaked. To remove the leak, edit this VLAN in Fabric Config.<'));
    assert.ok(!page.includes('Backend has no remove-leak path'));
});

// ---------------------------------------------------------------------------
// Edit VLAN: a VLAN with IPv6 SVI keys, an empty L2VNI field
// ---------------------------------------------------------------------------

const V6_VLAN = { description: 'v6', l2vni: 111, vrr_vmac: '44:38:39:ff:01:11', ipv6: true,
    vrr_vip6: 'fd00:111::1/64', even_ip6: 'fd00:111::2/64', odd_ip6: 'fd00:111::3/64' };
const EDIT_PROFILES = {
    V6: { vrr: { state: true }, vlans: { 111: { ...V6_VLAN, vrf: 'violet' } } },
    V6_NO_VRF: { vrr: { state: true }, vlans: { 112: V6_VLAN } },
    V4: { vrr: { state: true }, vlans: { 610: { description: 'bmc', l2vni: 100610, vrf: 'mgt', vrr_vip: '198.51.100.1/24',
        even_ip: '198.51.100.2/24', odd_ip: '198.51.100.3/24', vrr_vmac: '44:38:39:ff:06:10' } } },
    NO_VNI: { vrr: { state: false }, vlans: { 2100: { description: 'wan', vrf: 'mgt', ip: '192.0.2.1/29' } } },
    // an SVI the role renders from the even/odd pair alone: no vrf, no VIP, no single IP
    PAIR_ONLY: { vlans: { 3200: { description: 'pair', l2vni: 103200, even_ip: '192.0.2.4/29', odd_ip: '192.0.2.5/29',
        ipv6: false } } },
};
const V6_HINT = 'This VLAN has IPv6 SVI settings (even_ip6, odd_ip6, vrr_vip6) that this form cannot edit. ' +
    'Its SVI, VRF and VRR settings are kept as they are; only the profile name, description and L2VNI can be changed here.';

function editDialog(updateReply = { success: true }) {
    const p = open({ 'get-vrfs': { success: true, vrfs: ['default', 'mgt', 'violet'] }, 'update-vlan': updateReply });
    p.seed({ vlanProfiles: EDIT_PROFILES });
    return p;
}

test('edit: an IPv6 SVI is shown as present and locked', async () => {
    const p = editDialog();
    await p.run('editVlan("V6")');
    assert.equal(p.element('edit-vlan-svi-enabled').checked, true);
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, true);
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), false);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'block');
    assert.equal(p.element('edit-svi-locked-hint').textContent, V6_HINT);
});

test('edit: a locked save posts the freshly filled form, not the VLAN opened before', async () => {
    const p = editDialog();
    await p.run('editVlan("V4")');
    await p.run('editVlan("V6_NO_VRF")');
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, true);
    assert.equal(p.element('edit-svi-locked-hint').textContent, V6_HINT);
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'V6_NO_VRF', profile_name: 'V6_NO_VRF', vlan_id: 112,
        description: 'v6', l2vni: 111, svi_enabled: true, vrr_enabled: false, vrf: 'default', gateway_ip: '' }]);
});

test('edit: the lock is gone when an IPv4 VLAN is opened next', async () => {
    const p = editDialog();
    await p.run('editVlan("V6")');
    await p.run('editVlan("V4")');
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, false);
    assert.equal(p.element('edit-svi-locked-hint').style.display, 'none');
    assert.equal(p.element('edit-svi-locked-hint').textContent, '');
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), true);
    assert.equal(p.element('edit-vlan-vrr-vmac').value, '44:38:39:ff:06:10');
});

test('edit: a note from the backend is added to the success message', async () => {
    let p = editDialog({ success: true, warning: 'W' });
    await p.run('editVlan("V6")');
    await p.run('saveVlanEdit()');
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully! Run Generate, then Deploy, to apply changes.\nNote: W');
    p = editDialog();
    await p.run('editVlan("V4")');
    await p.run('saveVlanEdit()');
    assert.equal(p.alerts.at(-1), 'VLAN updated successfully! Run Generate, then Deploy, to apply changes.');
});

test('edit: an SVI that is only an even/odd pair is shown as on and saved back', async () => {
    const p = editDialog();
    await p.run('editVlan("PAIR_ONLY")');
    assert.equal(p.element('edit-vlan-svi-enabled').checked, true);
    assert.equal(p.element('edit-vlan-svi-enabled').disabled, false);
    assert.equal(p.element('edit-vlan-vrr-enabled').checked, true);
    assert.equal(p.element('edit-svi-fields').classList.contains('visible'), true);
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'PAIR_ONLY', profile_name: 'PAIR_ONLY', vlan_id: 3200,
        description: 'pair', l2vni: 103200, svi_enabled: true, vrr_enabled: true, vrf: 'default', vrr_vip: '',
        even_ip: '192.0.2.4/29', odd_ip: '192.0.2.5/29' }]);
});

test('edit: a VLAN without an L2VNI posts none', async () => {
    const p = editDialog();
    await p.run('editVlan("NO_VNI")');
    assert.equal(p.element('edit-vlan-l2vni').value, '');
    await p.run('saveVlanEdit()');
    assert.deepEqual(p.posts('update-vlan'), [{ original_name: 'NO_VNI', profile_name: 'NO_VNI', vlan_id: 2100,
        description: 'wan', l2vni: null, svi_enabled: true, vrr_enabled: false, vrf: 'mgt', gateway_ip: '192.0.2.1/29' }]);
});

// ---------------------------------------------------------------------------
// Edit Port Profile: values the VLAN dropdowns do not list
// ---------------------------------------------------------------------------

const DROPDOWN_VLANS = { RACK: { vlans: { 603: {} } }, TENANT: { vlans: { 100: {}, 101: {} } } };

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

test('port profile: an access VLAN no VLAN profile has is shown and saved back', async () => {
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'access', access_vlan: 3010, description: 'console' });
    assert.equal(p.alerts.includes('Please select an access VLAN'), false);
    assert.equal(p.posts('update-port-profile').length, 1);
    assert.equal(p.posts('update-port-profile')[0].access_vlan, 3010);
    const option = p.element('edit-pp-access-vlan').options.find(o => o.value === '3010');
    assert.equal(option.textContent, '3010 (custom)');
});

test('port profile: an access VLAN of a VLAN profile gets no second option', async () => {
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'access', access_vlan: 603 });
    assert.equal(p.posts('update-port-profile')[0].access_vlan, 603);
    assert.deepEqual(optionValues(p.element('edit-pp-access-vlan')), ['', '100', '101', '603']);
});

test('port profile: a range in the allowed list is sent back as the range', async () => {
    let p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_list: ['60-250'] });
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, ['60-250']);
    p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_list: [100, '300-399', 3010] });
    assert.deepEqual(p.posts('update-port-profile')[0].trunk_allowed_vlans, [100, '300-399', 3010]);
});

test('port profile: a native VLAN no VLAN profile has is not dropped', async () => {
    let p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_all: true, trunk_untagged: 1 });
    assert.equal(p.posts('update-port-profile')[0].native_vlan, 1);
    assert.equal(p.posts('update-port-profile')[0].trunk_allowed_vlan_all, true);
    p = await saveUnchangedPortProfile({ sw_port_mode: 'trunk', trunk_allowed_vlan_all: true });
    assert.equal('native_vlan' in p.posts('update-port-profile')[0], false);
});

test('port profile: a stored value that is no VLAN ID reaches the API as it is', async () => {
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'access', access_vlan: '{{ mgmt_vlan }}' });
    assert.equal(p.posts('update-port-profile')[0].access_vlan, '{{ mgmt_vlan }}');
});

test('port profile: an access profile without a VLAN still asks for one', async () => {
    const p = await saveUnchangedPortProfile({ sw_port_mode: 'access' });
    assert.deepEqual(p.alerts, ['Please select an access VLAN']);
    assert.deepEqual(p.posts('update-port-profile'), []);
});

test('port profile: an option added for one profile is gone for the next', () => {
    const p = portProfileDialog({ A: { sw_port_mode: 'access', access_vlan: 3010 }, B: { sw_port_mode: 'access', access_vlan: 603 } });
    p.run('openEditPortProfileModal("A")');
    p.run('openEditPortProfileModal("B")');
    assert.deepEqual(optionValues(p.element('edit-pp-access-vlan')), ['', '100', '101', '603']);
    assert.equal(p.element('edit-pp-access-vlan').value, '603');
});

// ---------------------------------------------------------------------------
// Report table: multi-VLAN profiles, host-local VLANs, summary cards
// ---------------------------------------------------------------------------

const MULTI = { vlans: {
    2001: { description: 'transit-default', vrr_vip: '192.0.2.1/29' },
    2002: { description: 'transit-core', vrr_vip: '192.0.2.9/29', vrf: 'core' },
    2003: { description: 'transit-tenant', vrr_vip: '192.0.2.17/29', vrf: 'amber' },
    2004: { description: 'transit-spare', vrr_vip: '192.0.2.25/29' },
} };
const VIPS = ['192.0.2.1/29', '192.0.2.9/29', '192.0.2.17/29', '192.0.2.25/29'];
const HOST_VLANS = [
    { device: 'leaf-a', group: 'inband', vlan_id: '100', description: 'cpu', l2vni: 100100, vrf: 'core',
        ip: '198.51.100.249/24', vrr_vip: '198.51.100.254/24', ip6: null, vrr_vip6: null },
    { device: 'leaf-b', group: 'inband', vlan_id: '100', description: 'cpu', l2vni: 100100, vrf: 'core',
        ip: '198.51.100.248/24', vrr_vip: '198.51.100.254/24', ip6: null, vrr_vip6: null },
];
const UNASSIGNED_100 = { vlans: { 100: { description: 'unassigned', l2vni: 100100, vrf: 'other' } } };

// html: the VLAN Profiles table. hostHtml: what the Host-local VLANs section,
// a section of its own under it, holds; hostShown: whether that section shows
function report(state) {
    const p = open();
    p.seed({ vlanProfiles: {}, vlanDeviceMap: {}, hostVlans: [], ...state });
    p.run('renderTable()');
    return { p, html: p.element('content-area').innerHTML, hostHtml: p.element('host-vlans-content').innerHTML,
        hostShown: p.element('host-vlans').style.display !== 'none' };
}
// The main row and the expanded row of one profile
const rowsOf = (html, name) => {
    const main = html.slice(html.indexOf(`<tr class="expandable" data-action="toggle-devices" data-vlan="${name}">`),
        html.indexOf(`<tr class="device-list-row" id="devices-${name}">`));
    const rest = html.slice(html.indexOf(`<tr class="device-list-row" id="devices-${name}">`));
    return { main, expanded: rest.slice(0, rest.indexOf('</tr>')) };
};

test('report: getVlanDetails keeps its summary of a multi-VLAN profile', () => {
    const p = open();
    p.seed({ multi: MULTI });
    assert.equal(p.run('JSON.stringify(getVlanDetails(multi))'), JSON.stringify({ vlanId: '2001-2004', vrf: 'core',
        description: 'transit-default', l2vni: '-', vrrVip: '-', ip: '-', vrrVip6: '', ip6: '', vlanCount: 4, hasL3: true, subnet: '-' }));
});

test('report: getVlanRows gives every VLAN of a profile its own values', () => {
    const p = open();
    p.seed({ multi: MULTI });
    const rows = JSON.parse(p.run('JSON.stringify(getVlanRows(multi))'));
    assert.deepEqual(rows.map(r => r.vlanId), ['2001', '2002', '2003', '2004']);
    assert.deepEqual(rows.map(r => r.vrf), ['default', 'core', 'amber', 'default']);
    assert.deepEqual(rows.map(r => r.vrrVip), VIPS);
    assert.equal(p.run('JSON.stringify(getVlanRows({}))'), '[]');
});

test('report: a multi-VLAN profile row names every VRF and leaves the values to the expanded row', () => {
    const { html, hostShown } = report({ vlanProfiles: { TRANSIT: MULTI }, vlanDeviceMap: { TRANSIT: ['edge-1', 'edge-2'] },
        leakedSubnets: { '192.0.2.8/29': { target_vrf: 'amber', route_map: 'IMPORT_X' } } });
    const { main, expanded } = rowsOf(html, 'TRANSIT');
    for (const vrf of ['default', 'core', 'amber']) assert.ok(main.includes(`>${vrf}</span>`), vrf);
    assert.equal(main.split('>default</span>').length - 1, 1);
    // VIP and Leak To have per-VLAN values, IP and L2VNI have none
    assert.equal(main.split('>per VLAN</span>').length - 1, 2);
    for (const vip of VIPS) {
        assert.ok(!main.includes(vip), vip);
        assert.ok(expanded.includes(`<span class="badge badge-orange">${vip}</span>`), vip);
    }
    assert.ok(expanded.includes('<span class="vlan-name">VLAN 2003</span>'));
    assert.ok(expanded.includes('transit-tenant'));
    assert.ok(expanded.includes('data-device="edge-1"') && expanded.includes('data-device="edge-2"'));
    // the device chips (with their remove buttons) come before the per-VLAN lines
    assert.ok(expanded.indexOf('data-device="edge-2"') < expanded.indexOf('<span class="vlan-name">VLAN 2001</span>'));
    assert.ok(!hostShown);
});

test('report: an L2-only range profile gets no per-VLAN lines', () => {
    // as bulk-create-vlans writes it: up to 500 VLANs that differ in the L2VNI only
    const vlans = {};
    for (let vid = 100; vid <= 599; vid++) vlans[vid] = { description: 'range', l2vni: 100000 + vid };
    const { html } = report({ vlanProfiles: { RANGE: { vlans } }, vlanDeviceMap: { RANGE: ['edge-1'] } });
    const { main, expanded } = rowsOf(html, 'RANGE');
    assert.ok(!expanded.includes('VLAN 100') && !expanded.includes('L2VNI'));
    assert.ok(expanded.includes('data-action="remove-vlan-device" data-vlan="RANGE" data-device="edge-1"'));
    assert.ok(expanded.length < 1000, `expanded row is ${expanded.length} characters`);
    assert.ok(main.includes('<td>100-599</td>'));
    assert.ok(main.includes('>L2 Only</span></td>'));
    // nothing to expand for: the row itself sums up the L2VNIs like the VLAN IDs
    assert.ok(!main.includes('per VLAN'));
    assert.ok(main.includes('<td><span title="First and last L2VNI of the profile">100100-100599</span></td>'));
    // a range without any L2VNI shows none
    const bare = report({ vlanProfiles: { BARE: { vlans: { 700: {}, 701: {} } } }, vlanDeviceMap: { BARE: [] } });
    assert.equal(rowsOf(bare.html, 'BARE').main.split('<td>-</td>').length - 1, 4);
});

test('report: a VLAN with an IPv6 gateway is routed, and a dual-stack one shows both addresses', () => {
    const { html } = report({ vlanDeviceMap: {}, vlanProfiles: {
        V6: { vlans: { 20: { ipv6: true, vrr_vip6: 'fd00:20::1/64', even_ip6: 'fd00:20::2/64', odd_ip6: 'fd00:20::3/64' } } },
        ONE: { vlans: { 21: { ipv6: true, ip6: 'fd00:21::1/64' } } },
        DUAL: { vlans: { 22: { vrf: 'core', vrr_vip: '192.0.2.1/24', ipv6: true, vrr_vip6: 'fd00:22::1/64' } } },
        MANY: { vlans: { 23: { l2vni: 100023 }, 24: { ip6: 'fd00:24::1/64' } } } } });
    const badge = (color, address) => `<td><span class="badge badge-${color}">${address}</span></td>`;
    assert.ok(rowsOf(html, 'V6').main.includes(badge('orange', 'fd00:20::1/64')) && rowsOf(html, 'V6').main.includes('>default</span>'));
    assert.ok(rowsOf(html, 'ONE').main.includes(badge('blue', 'fd00:21::1/64')) && rowsOf(html, 'ONE').main.includes('>default</span>'));
    assert.ok(rowsOf(html, 'DUAL').main.includes(badge('orange', '192.0.2.1/24</span><br><span class="badge badge-orange">fd00:22::1/64')));
    assert.ok(rowsOf(html, 'MANY').main.includes('>per VLAN</span>') && rowsOf(html, 'MANY').expanded.includes('IP <span class="badge badge-blue">fd00:24::1/64</span>'));
});

test('report: a range as the key of a profile is its VLANs', () => {
    const { p, html } = report({ vlanProfiles: { RANGE: { vlans: { '601-610': { description: 'storage' } } }, WIDE: { vlans: { 7: {}, '9-9': {}, '30-20': {} } } },
        vlanDeviceMap: { RANGE: ['edge-1'] } });
    assert.ok(rowsOf(html, 'RANGE').main.includes('<td>601-610</td>') && rowsOf(html, 'WIDE').main.includes('<td>7, 9</td>'));
    assert.equal(p.run('JSON.stringify(getVlanOptions().map(o => o.id))'), '[7,9,601,602,603,604,605,606,607,608,609,610]');
});

test('report: a VLAN of a group whose devices are not known is not called unused', () => {
    const file = 'group_vars/leafs/vlans.yaml';
    const { p, html } = report({ vlanProfiles: { A: { vlans: { 10: {} } }, B: { vlans: { 11: {} } }, C: { vlans: { 12: {} } } },
        vlanDeviceMap: { A: [], B: ['leaf-a'], C: [] }, groupFiles: { A: [file], B: [file] } });
    for (const name of ['A', 'B']) assert.match(rowsOf(html, name).main, /title="NFA reads the groups from [^"]*INI format, and does not know the devices of group_vars\/leafs\/vlans\.yaml">\+ a group, devices not known</);
    assert.ok(rowsOf(html, 'A').expanded.includes(`Listed in ${file}, for a group whose devices NFA does not know`));
    assert.ok(!rowsOf(html, 'C').main.includes('a group') && rowsOf(html, 'C').expanded.includes('No devices assigned'));
    p.run('updateSummary()');
    assert.equal(p.element('unused-vlans').textContent, 1);
    const dialog = name => { p.run(`confirmDeleteVlan('${name}')`); return p.element('affected-devices-list').innerHTML; };
    const warning = `Warning: ${file} lists this VLAN for a group, and NFA does not know its devices. They lose the VLAN as well.`;
    assert.ok(dialog('A').includes(warning) && !dialog('A').includes('not assigned to any'));
    assert.ok(dialog('B').includes(warning) && dialog('B').includes('assigned to 1 device(s)'));
    assert.ok(!dialog('C').includes('Warning') && dialog('C').includes('not assigned to any devices'));
});

test('report: a single-VLAN profile row shows its own values', () => {
    const { html } = report({ vlanProfiles: { V4: EDIT_PROFILES.V4 }, vlanDeviceMap: { V4: ['leaf-a'] } });
    const { main, expanded } = rowsOf(html, 'V4');
    assert.ok(main.includes('<td><span class="badge badge-orange">198.51.100.1/24</span></td>'));
    assert.ok(main.includes('<td>100610</td>'));
    assert.ok(main.includes('>mgt</span></td>'));
    assert.ok(!main.includes('per VLAN') && !main.includes('host-local'));
    assert.ok(!expanded.includes('VLAN 610'));
});

test('report: host-local VLANs are listed and flagged on the profile with the same ID', () => {
    const { p, html, hostHtml, hostShown } = report({ vlanProfiles: { VLAN_100: UNASSIGNED_100 },
        vlanDeviceMap: { VLAN_100: [] }, hostVlans: HOST_VLANS });
    const { main } = rowsOf(html, 'VLAN_100');
    assert.ok(main.includes('title="Defined in vlan_unique on: leaf-a, leaf-b">+ host-local on 2 devices</div>'));
    // The section has the header bar the other sections have, and the table
    // is not part of the VLAN Profiles section
    const section = page.slice(page.indexOf('<div class="dashboard-section" id="host-vlans"'), page.indexOf('<!-- Port Profiles Section -->'));
    assert.match(section, /<div class="section-header">\s*<svg [\s\S]*?<\/svg>\s*Host-local VLANs\s*<span class="section-tag">vlan_unique<\/span>/);
    assert.ok(section.includes('<div class="section-content" id="host-vlans-content"></div>'));
    assert.ok(page.indexOf('id="content-area"') < page.indexOf('id="host-vlans"'));
    assert.ok(hostShown && !html.includes('host-vlan-table'));
    const block = hostHtml;
    assert.ok(block.startsWith('\n                <div class="section-note">2 VLAN entries'));
    // The table has the columns of the profile table, in the same order. The
    // vlan_unique group stands where the profile name is and the device where
    // the devices of a profile are; the columns of the expand arrow and of
    // the actions are empty.
    const heads = table => [...table.slice(table.indexOf('<thead>'), table.indexOf('</thead>'))
        .matchAll(/<th\b[^>]*>([^<]*)/g)].map(m => m[1].trim());
    const profileHeads = heads(html), hostHeads = heads(block);
    assert.deepEqual(profileHeads, ['', 'VLAN Profile', 'ID', 'VRR VIP', 'IP', 'VRF', 'L2VNI', 'Leak To', 'Description',
        'Devices', 'Actions']);
    assert.deepEqual(hostHeads, ['', 'Group', 'ID', 'VRR VIP', 'IP', 'VRF', 'L2VNI', 'Leak To', 'Description',
        'Device', '']);
    assert.deepEqual(hostHeads.slice(2, 9), profileHeads.slice(2, 9));
    // one <col> per column: the page gives them the widths of the profile table
    assert.ok(block.includes('<colgroup>' + '<col>'.repeat(11) + '</colgroup>'));
    const cells = block.slice(block.indexOf('<tbody>')).split('<tr>')[1].split('<td').slice(1);
    assert.equal(cells.length, 11);
    // the first column holds a hidden arrow where the profile table has its expand arrow
    assert.ok(cells[0].includes('<span class="expand-icon" style="visibility: hidden;">›</span>'));
    assert.ok(cells[1].includes('<span class="vlan-name">inband</span>'));
    assert.ok(cells[2].startsWith('>100</td>'));
    assert.ok(cells[9].includes('data-action="open-device" data-device="leaf-a"'));
    assert.ok(cells[10].startsWith('></td>'));
    // VLAN 100 on two devices is two entries of one VLAN ID
    assert.ok(block.includes('2 VLAN entries (1 VLAN ID) on 2 devices are defined directly in host_vars (vlan_unique), ' +
        'not through a VLAN profile. They are deployed like profile VLANs but cannot be edited on this page.'));
    assert.ok(block.includes('<table class="data-table" id="host-vlan-table">'));
    for (const hv of HOST_VLANS) {
        assert.ok(block.includes(`data-action="open-device" data-device="${hv.device}"`), hv.device);
        assert.ok(block.includes(`<span class="badge badge-blue">${hv.ip}</span>`), hv.ip);
    }
    assert.ok(!block.includes('data-action="edit-vlan"') && !block.includes('remove-btn'));
    // Only the profile table is sortable and filterable
    assert.ok(!block.includes('sortable') && !block.includes('data-filterable'));
    // The unassigned profile still counts as unused
    p.run('updateSummary()');
    assert.equal(p.element('unused-vlans').textContent, 1);
});

test('report: host-local VLANs are shown when there is no VLAN profile', () => {
    const { html, hostHtml, hostShown } = report({ hostVlans: HOST_VLANS.slice(0, 1) });
    assert.ok(html.includes('No VLAN profiles found.') && hostShown);
    assert.ok(hostHtml.includes('1 VLAN entry (1 VLAN ID) on 1 device is defined directly in host_vars (vlan_unique), ' +
        'not through a VLAN profile. It is deployed like profile VLANs but cannot be edited on this page.'));
    // No host-local VLAN: the section is hidden and empty
    const none = report({});
    assert.ok(!none.hostShown && none.hostHtml === '' && !none.html.includes('host-vlan'));
    // and it empties again when the last one is gone
    const p = open();
    p.seed({ vlanProfiles: {}, vlanDeviceMap: {}, hostVlans: HOST_VLANS });
    p.run('renderTable()');
    assert.equal(p.element('host-vlans').style.display, '');
    p.seed({ hostVlans: [] });
    p.run('renderTable()');
    assert.equal(p.element('host-vlans').style.display, 'none');
    assert.equal(p.element('host-vlans-content').innerHTML, '');
});

test('report: a host-local VLAN shows the leak of its subnet like a profile VLAN', () => {
    const leaked = { '198.51.100.0/24': { target_vrf: 'amber', route_map: 'IMPORT_X' } };
    const withLeak = report({ hostVlans: HOST_VLANS, leakedSubnets: leaked }).hostHtml;
    const cell = row => row.split('<td').slice(1)[7];
    const rows = withLeak.slice(withLeak.indexOf('<tbody>')).split('<tr>').slice(1);
    assert.equal(rows.length, HOST_VLANS.length);
    for (const row of rows) assert.match(cell(row), /^><span class="badge [a-z-]+">amber<\/span><\/td>/);
    // no leak for the subnet, and no leak for a VLAN without an address
    const none = report({ hostVlans: HOST_VLANS }).hostHtml;
    for (const row of none.slice(none.indexOf('<tbody>')).split('<tr>').slice(1)) assert.ok(cell(row).startsWith('>-</td>'));
    const l2 = report({ hostVlans: [{ device: 'leaf-a', group: 'g', vlan_id: '51', l2vni: 100051 }],
        leakedSubnets: leaked }).hostHtml;
    assert.ok(cell(l2.slice(l2.indexOf('<tbody>')).split('<tr>')[1]).startsWith('>-</td>'));
});

test('report: the VRF of a host-local VLAN follows what the role renders', () => {
    const v6 = { device: 'leaf-a', group: 'g', vlan_id: '50', ip6: 'fd00:50::2/64', vrr_vip6: 'fd00:50::1/64' };
    const l2 = { device: 'leaf-a', group: 'g', vlan_id: '51', vrf: 'core', l2vni: 100051 };
    const escaped = { device: 'leaf-<a>', group: 'g', vlan_id: '52', description: '<b>x</b>' };
    const html = report({ hostVlans: [v6, l2, escaped] }).hostHtml;
    assert.ok(html.includes('3 VLAN entries (3 VLAN IDs) on 2 devices are defined directly in host_vars'));
    const rows = html.slice(html.indexOf('<tbody>')).split('<tr>').slice(1);
    // an SVI without a vrf key is in the default VRF
    assert.ok(rows[0].includes('<span class="badge badge-blue">fd00:50::2/64</span>'));
    assert.ok(rows[0].includes('<span class="badge badge-orange">fd00:50::1/64</span>'));
    assert.ok(rows[0].includes('>default</span>'));
    // no ip and no ip6: the role renders no SVI, whatever vrf says
    assert.ok(rows[1].includes('>L2 Only</span>') && !rows[1].includes('>core<'));
    assert.ok(rows[2].includes('data-device="leaf-&lt;a&gt;"') && rows[2].includes('&lt;b&gt;x&lt;/b&gt;'));
    assert.ok(!html.includes('<b>x</b>'));
});

test('report: the cards are labelled by what they count', async () => {
    for (const label of ['VLAN Profiles', 'Devices with VLANs', 'Unused Profiles']) {
        assert.ok(page.includes(`<div class="card-label">${label}</div>`), label);
    }
    for (const label of ['Total VLANs', 'Total Devices', 'Unused VLANs']) assert.ok(!page.includes(label), label);
    const p = open({ 'get-vlan-report': { success: true, vlan_profiles: { VLAN_100: UNASSIGNED_100, TRANSIT: MULTI },
        vlan_device_map: { VLAN_100: [], TRANSIT: ['edge-1'] }, host_vlans: HOST_VLANS, device_count: 3, vrf_count: 4 } });
    await p.run('loadData()');
    assert.equal(p.run('hostVlans.length'), 2);
    assert.equal(p.element('total-vlans').textContent, 2);
    assert.equal(p.element('total-devices').textContent, 3);
    assert.equal(p.element('unused-vlans').textContent, 1);
    assert.equal(p.element('vrf-count').textContent, 4);
});
