import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config page, Edit VLAN: the leak targets belong to the VRF of the
// VLAN (a VRF is offered when it imports from that VRF). Run from the page's
// own script in a node vm; a control is changed the way a user changes it,
// which runs the onchange the page markup declares for it.
// - Changing the VRF reloads the targets; a target that was picked for the
//   VRF the VLAN is leaving is not saved and not announced.
// - A save that overtakes the reload does not use the old list either.
// - A VLAN that was leaked and moves to another VRF has that leak removed.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

const attr = (attrs, name) => new RegExp(`\\b${name}="([^"]*)"`).exec(attrs)?.[1];
const kinds = {}, handlers = {};
for (const [, tag, attrs] of page.matchAll(/<(input|select)\b([^>]*)>/g)) {
    const id = attr(attrs, 'id');
    if (!id) continue;
    kinds[id] = tag === 'select' ? 'select' : (attr(attrs, 'type') || 'text');
    handlers[id] = attr(attrs, 'onchange');
}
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
    // Like a browser, new markup rebuilds the options of a select and shows the
    // first one, and selecting an option deselects the others
    set innerHTML(html) {
        this.html = String(html);
        if (this.kind !== 'select') return;
        const select = this;
        // Like a browser, attribute values and text are read with their entities decoded
        const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
            .replace(/&#0?39;/g, "'").replace(/&amp;/g, '&');
        this.options = [...this.html.matchAll(/<option value="([^"]*)"(?: data-routemap="([^"]*)")?[^>]*>([^<]*)<\/option>/g)]
            .map(([, value, routemap, text], index) => ({ value: decode(value), textContent: decode(text), chosen: index === 0,
                get selected() { return this.chosen; },
                set selected(state) { if (state) select.options.forEach(o => { o.chosen = false; }); this.chosen = Boolean(state); },
                dataset: routemap === undefined ? {} : { routemap: decode(routemap) } }));
    }
    get value() { return this.kind === 'select' ? (this.options.find(o => o.selected)?.value ?? '') : this.text; }
    set value(value) {
        const text = value === null || value === undefined ? '' : String(value);
        if (this.kind === 'select') {
            this.options.forEach(o => { o.chosen = false; });
            const option = this.options.find(o => o.value === text);
            if (option) option.chosen = true;
        } else {
            this.text = text;
        }
    }
    get selectedOptions() { return this.options.filter(o => o.selected); }
    reset() {}
    addEventListener() {}
}

const settle = async () => { for (let i = 0; i < 4; i++) await new Promise(resolve => setImmediate(resolve)); };

// replies: action -> reply object, or a function that returns one (or a promise of one)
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
        NFAAuth: { check: async () => false },
        document: { getElementById: element, addEventListener() {} },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            const reply = typeof replies[call.action] === 'function' ? await replies[call.action](call) : replies[call.action];
            return { json: async () => reply ?? { success: true } };
        },
    });
    vm.runInContext(script, context);
    const run = code => vm.runInContext(code, context);
    run('selectDevice = async () => {};');
    return {
        element, calls, run,
        posts: action => calls.filter(c => c.action === action).map(c => c.body),
        seed(state) {
            context.seedState = state;
            run(Object.keys(state).map(name => `${name} = seedState.${name};`).join(' '));
        },
        // What a user does: the control changes, then its onchange from the page markup runs
        async change(id, props) {
            Object.assign(element(id), props);
            if (handlers[id]) await run(handlers[id]);
            await settle();
        },
        targets: () => element('edit-vlan-leak-target-vrf').options.map(o => [o.value, o.dataset.routemap]),
        html: () => element('output-modal-content').innerHTML,
    };
}

const flat = (vlanId, vlan) => ({
    vlan_id: String(vlanId), vlan_count: 1, description: vlan.description || '', vrf: vlan.vrf || 'default',
    l2vni: vlan.l2vni ?? null, vrr_enabled: false, vrr_vip: null, even_ip: null, odd_ip: null, ip: vlan.ip ?? null,
    vlans: { [vlanId]: vlan },
});
const VRFS = ['default', 'exit', 'infra', 'storage', 'tenant2'];
const PROFILES = { VLAN_NEW: flat(500, { description: 'new', l2vni: 100500, vrf: 'exit', ip: '10.50.0.1/24' }) };
// infra imports from exit, tenant2 from storage
const targetsReply = routeMapOfTenant2 => ({ success: true, leaking_map: {
    exit: [{ target_vrf: 'infra', route_map: 'IMPORT_X' }],
    storage: [{ target_vrf: 'tenant2', route_map: routeMapOfTenant2 }] } });
const LEAKED = { '10.50.0.0/24': { target_vrf: 'infra', target_vrfs: ['infra'], route_map: 'IMPORT_X' } };
const NO_TARGET = '<p style="color: #ff6b6b;"><strong>Leaking failed:</strong> no target VRF was selected.</p>';

async function dialog({ routeMapOfTenant2 = 'IMPORT_Y', leaked = false, replies = {} } = {}) {
    const p = open({ 'get-vrfs': { success: true, vrfs: VRFS }, 'get-leaking-targets': targetsReply(routeMapOfTenant2),
        'add-subnet-leak': { success: true, count: 2 }, 'remove-subnet-leak': { success: true, count: 2 }, ...replies });
    p.seed({ vlanProfiles: PROFILES, leakedSubnets: leaked ? LEAKED : {} });
    await p.run('editVlan("VLAN_NEW")');
    await settle();
    assert.equal(p.element('edit-vlan-vrf').value, 'exit');
    return p;
}

test('edit: the VRF select reloads the leak targets', () => {
    assert.equal(handlers['edit-vlan-vrf'], 'onEditVlanVrfChange()');
});

test('edit: a target picked before the VRF was changed is not saved and not announced', async () => {
    for (const routeMapOfTenant2 of ['IMPORT_Y', 'IMPORT_X']) {
        const p = await dialog({ routeMapOfTenant2 });
        await p.change('edit-vlan-leaking-enabled', { checked: true });
        assert.deepEqual(p.targets(), [['', undefined], ['infra', 'IMPORT_X']]);
        await p.change('edit-vlan-leak-target-vrf', { value: 'infra' });
        await p.change('edit-vlan-vrf', { value: 'storage' });
        // the list is the one of the new VRF and nothing of it is picked
        assert.deepEqual(p.targets(), [['', undefined], ['tenant2', routeMapOfTenant2]]);
        assert.equal(p.element('edit-vlan-leak-target-vrf').value, '');
        await p.run('saveVlanEdit()');
        await settle();
        assert.equal(p.posts('update-vlan')[0].vrf, 'storage');
        assert.deepEqual(p.posts('add-subnet-leak'), [], routeMapOfTenant2);
        assert.ok(!p.html().includes('infra'), p.html());
        assert.ok(p.html().includes(NO_TARGET), p.html());
    }
});

test('edit: a target of the new VRF is saved through its own route-map', async () => {
    const p = await dialog();
    await p.change('edit-vlan-leaking-enabled', { checked: true });
    await p.change('edit-vlan-leak-target-vrf', { value: 'infra' });
    await p.change('edit-vlan-vrf', { value: 'storage' });
    await p.change('edit-vlan-leak-target-vrf', { value: 'tenant2' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_Y' }]);
    assert.ok(p.html().includes('<p><strong>Leaking:</strong> 10.50.0.0/24 → tenant2 (2 device(s))</p>'), p.html());
});

test('edit: a save that overtakes the reload of the targets does not use the old list', async () => {
    let release, held = false;
    const p = await dialog({ replies: { 'get-leaking-targets': () => held
        ? new Promise(resolve => { release = () => resolve(targetsReply('IMPORT_Y')); })
        : targetsReply('IMPORT_Y') } });
    await p.change('edit-vlan-leaking-enabled', { checked: true });
    await p.change('edit-vlan-leak-target-vrf', { value: 'infra' });
    held = true;
    await p.change('edit-vlan-vrf', { value: 'storage' });
    // the reply for storage is still on its way: the list on screen is the one of exit
    assert.deepEqual(p.targets(), [['', undefined], ['infra', 'IMPORT_X']]);
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.ok(p.html().includes(NO_TARGET), p.html());
    release();
    await settle();
});

test('edit: a leaked VLAN that moves to another VRF has the leak of the old VRF removed', async () => {
    for (const routeMapOfTenant2 of ['IMPORT_Y', 'IMPORT_X']) {
        const p = await dialog({ routeMapOfTenant2, leaked: true });
        assert.equal(p.element('edit-vlan-leaking-enabled').checked, true);
        assert.equal(p.element('edit-vlan-leak-target-vrf').value, 'infra');
        await p.change('edit-vlan-vrf', { value: 'storage' });
        await p.run('saveVlanEdit()');
        await settle();
        assert.deepEqual(p.posts('remove-subnet-leak'), [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_X' }], routeMapOfTenant2);
        assert.deepEqual(p.posts('add-subnet-leak'), [], routeMapOfTenant2);
        assert.ok(p.html().includes('<p><strong>Leaking removed:</strong> 10.50.0.0/24 (2 device(s))</p>'), p.html());
        assert.ok(p.html().includes(NO_TARGET), p.html());
    }
});

test('edit: without a VRF change the leak is saved and kept as before', async () => {
    // a new leak
    let p = await dialog();
    await p.change('edit-vlan-leaking-enabled', { checked: true });
    await p.change('edit-vlan-leak-target-vrf', { value: 'infra' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_X' }]);
    assert.ok(p.html().includes('<p><strong>Leaking:</strong> 10.50.0.0/24 → infra (2 device(s))</p>'), p.html());

    // an existing leak, saved untouched: nothing is removed, and no device that lacks it on purpose gets it
    p = await dialog({ leaked: true });
    await p.change('edit-vlan-description', { value: 'another text' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.equal(p.posts('update-vlan')[0].description, 'another text');
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[], []]);
    assert.ok(!p.html().includes('Leaking'), p.html());

});

test('edit: a save takes nothing from the form of another VLAN that is open when the answer comes', async () => {
    let p = null;
    const replies = { 'update-vlan': async () => {
        p.seed({ vlanProfiles: { ...PROFILES, OTHER: flat(600, { l2vni: 100600, vrf: 'storage', ip: '10.60.0.1/24' }) },
            leakedSubnets: { ...LEAKED, '10.60.0.0/24': { target_vrf: 'tenant2', target_vrfs: ['tenant2'], route_map: 'IMPORT_Y' } } });
        await p.run('editVlan("OTHER")');
        await settle();
        await p.change('edit-vlan-leaking-enabled', { checked: false });
        return { success: true };
    } };
    p = await dialog({ leaked: true, replies });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[], []]);
    assert.ok(p.html().includes('VLAN "VLAN_NEW" updated') && !p.html().includes('Leaking'), p.html());
    // and what is typed there stays
    assert.ok(p.element('vlan-edit-form-modal').classList.contains('visible'));

    // what was asked for the VLAN that was saved is done all the same
    p = await dialog({ leaked: true, replies });
    await p.change('edit-vlan-leaking-enabled', { checked: false });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('remove-subnet-leak'), [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_X' }]);
});

test('edit: the leak of a VLAN goes with its subnet, on the devices that have it', async () => {
    const had = { 'remove-subnet-leak': { success: true, count: 2, devices_updated: ['leaf1', 'leaf2'] } };
    const p = await dialog({ leaked: true, replies: had });
    await p.change('edit-vlan-gateway-ip', { value: '10.51.0.1/24' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('remove-subnet-leak'), [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_X' }]);
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.51.0.0/24', route_map: 'IMPORT_X', devices: ['leaf1', 'leaf2'] }]);

    // the lists have it already: after "removed" the leak seemed to be gone
    const there = await dialog({ leaked: true, replies: { ...had, 'add-subnet-leak': { success: true, count: 0, already_present: ['leaf1', 'leaf2'] } } });
    await there.change('edit-vlan-gateway-ip', { value: '10.51.0.1/24' });
    await there.run('saveVlanEdit()');
    await settle();
    assert.ok(there.html().includes('<p><strong>Leaking:</strong> 10.51.0.0/24 → infra (there already, 2 device(s))</p>'), there.html());

    // through another route-map it is a new leak, for every device with that list
    const q = await dialog({ leaked: true, replies: { ...had, 'get-leaking-targets': SHARED_TARGETS } });
    await q.change('edit-vlan-leak-target-vrf', { value: 'tenant9' });
    await q.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(q.posts('add-subnet-leak'), [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_Y' }]);
});

test('edit: on the page of a device that lacks the leak the box speaks for that device', async () => {
    const lacking = async (change, targets = targetsReply('IMPORT_Y'), leak = {}) => {
        const p = open({ 'get-vrfs': { success: true, vrfs: VRFS }, 'get-leaking-targets': targets,
            'add-subnet-leak': { success: true, count: 1 }, 'remove-subnet-leak': { success: true, count: 2, devices_updated: ['leaf1', 'leaf2'] } });
        p.seed({ vlanProfiles: PROFILES, selectedDevice: 'leaf3', leakedSubnets: { '10.50.0.0/24': { ...LEAKED['10.50.0.0/24'], not_on: ['leaf3'], ...leak } } });
        await p.run('editVlan("VLAN_NEW")');
        await settle();
        assert.equal(p.element('edit-vlan-leaking-enabled').checked, false);
        await change(p);
        await p.run('saveVlanEdit()');
        await settle();
        return [p.posts('remove-subnet-leak'), p.posts('add-subnet-leak'), p.html()];
    };
    const old = { subnet: '10.50.0.0/24', route_map: 'IMPORT_X' };
    // left as it is: no request to take the leak from the others
    let [gone, added, html] = await lacking(p => p.change('edit-vlan-description', { value: 'another text' }));
    assert.deepEqual([gone, added], [[], []]);
    assert.ok(!html.includes('Leaking'), html);
    // ticked: this device gets it as well, for the target that the others have
    const tick = p => p.change('edit-vlan-leaking-enabled', { checked: true });
    [gone, added] = await lacking(tick);
    assert.deepEqual([gone, added], [[], [{ ...old, devices: ['leaf3'] }]]);
    // which nobody offers any more: nothing is sent, and the answer says so
    [gone, added, html] = await lacking(tick, { success: true, leaking_map: { exit: [{ target_vrf: 'tenant9', route_map: 'IMPORT_Y' }] } });
    assert.deepEqual([gone, added], [[], []]);
    assert.ok(html.includes(NO_TARGET), html);
    // another target: for this device, and the others keep theirs
    [gone, added] = await lacking(async p => { await tick(p); await p.change('edit-vlan-leak-target-vrf', { value: 'tenant9' }); }, SHARED_TARGETS);
    assert.deepEqual([gone, added], [[], [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_Y', devices: ['leaf3'] }]]);
    // another subnet: the others keep the leak, and this one stays without
    const move = p => p.change('edit-vlan-gateway-ip', { value: '10.51.0.1/24' });
    [gone, added, html] = await lacking(move);
    assert.deepEqual([gone, added], [[old], [{ subnet: '10.51.0.0/24', route_map: 'IMPORT_X', devices: ['leaf1', 'leaf2'] }]]);
    assert.ok(html.includes('10.51.0.0/24 → infra ('), html);
    [gone, added] = await lacking(async p => { await tick(p); await move(p); });
    assert.deepEqual([gone, added], [[old], [{ subnet: '10.51.0.0/24', route_map: 'IMPORT_X', devices: ['leaf1', 'leaf2', 'leaf3'] }]]);
    // another VRF: the leak was one of the VRF it leaves
    const toStorage = p => p.change('edit-vlan-vrf', { value: 'storage' });
    [gone, added] = await lacking(toStorage);
    assert.deepEqual([gone, added], [[old], []]);
    // unless infra imports from the new one as well: it goes on for the others
    [gone, added, html] = await lacking(toStorage, targetsReply('IMPORT_Y'), { target_sources: { infra: ['exit', 'storage'] } });
    assert.deepEqual([gone, added], [[], []]);
    assert.ok(!html.includes('Leaking'), html);
});

test('edit: a leak that reaches its target from the new VRF as well stays where it is', async () => {
    // a VRF with services for all tenants imports from each of them through one route-map
    const both = { success: true, leaking_map: { exit: [{ target_vrf: 'infra', route_map: 'IMPORT_X' }], storage: [{ target_vrf: 'infra', route_map: 'IMPORT_X' }] } };
    const p = await dialog({ leaked: true, replies: { 'get-leaking-targets': both, 'remove-subnet-leak': { success: true, count: 1, devices_updated: ['leaf1'] } } });
    await p.change('edit-vlan-vrf', { value: 'storage' });
    assert.equal(p.element('edit-vlan-leak-target-vrf').value, 'infra');
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[], []]);
    assert.ok(!p.html().includes('Leaking'), p.html());
    // with another subnet it moves, on the devices that have it
    await p.run('editVlan("VLAN_NEW")');
    await settle();
    await p.change('edit-vlan-vrf', { value: 'storage' });
    await p.change('edit-vlan-gateway-ip', { value: '10.51.0.1/24' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')],
        [[{ subnet: '10.50.0.0/24', route_map: 'IMPORT_X' }], [{ subnet: '10.51.0.0/24', route_map: 'IMPORT_X', devices: ['leaf1'] }]]);
});

test('edit: a leak that could not be taken away, or that a group has, is not given to everybody', async () => {
    const move = async reply => {
        const p = await dialog({ leaked: true, replies: { 'remove-subnet-leak': reply } });
        await p.change('edit-vlan-gateway-ip', { value: '10.51.0.1/24' });
        await p.run('saveVlanEdit()');
        await settle();
        assert.deepEqual(p.posts('add-subnet-leak'), []);
        return p.html();
    };
    for (const [reply, reason] of [[{ success: false, error: 'leaf<7> is closed' }, 'leaf&lt;7&gt; is closed'], [() => { throw new Error('the answer was lost'); }, 'the answer was lost']]) {
        const html = await move(reply);
        assert.ok(html.includes(`<strong>Leaking removal failed:</strong> ${reason}`), html);
        assert.ok(html.includes('<strong>Not leaked:</strong> 10.51.0.0/24. The entry of 10.50.0.0/24 can still be in the prefix-list IMPORT_X'), html);
    }
    // only the file of a group has it: one leaf with a list of its own got the new subnet, and nobody else
    const html = await move({ success: true, count: 0, devices_updated: [], still_in: '10.50.0.0/24 is still in the prefix-list IMPORT_X of leaf1, which comes from group_vars/leafs.yaml.' });
    assert.ok(html.includes('which comes from group_vars/leafs.yaml. Add 10.51.0.0/24 there as well.') && !html.includes('failed'), html);
});

test('edit: while somebody else saves or deploys, the steps after the first wait', async () => {
    let refusals = 2;
    const p = await dialog({ leaked: true, replies: { 'remove-subnet-leak': () => refusals-- > 0
        ? { success: false, locked: true, error: 'Another config edit or Ansible job is running' } : { success: true, count: 1 } } });
    p.run('setTimeout = done => done()');
    await p.change('edit-vlan-leaking-enabled', { checked: false });
    await p.run('saveVlanEdit()');
    await settle();
    assert.equal(p.posts('remove-subnet-leak').length, 3);
    assert.ok(p.html().includes('<strong>Leaking removed:</strong>') && !p.html().includes('failed'), p.html());
});

test('edit: a leak that a device has from its group is not called removed', async () => {
    const p = await dialog({ leaked: true, replies: { 'remove-subnet-leak': { success: true, count: 0, still_in: '10.50.0.0/24 is still in ... of <leaf2>' } } });
    await p.change('edit-vlan-leaking-enabled', { checked: false });
    await p.run('saveVlanEdit()');
    await settle();
    assert.ok(!p.html().includes('Leaking removed') && p.html().includes('10.50.0.0/24 is still in ... of &lt;leaf2&gt;'), p.html());
});

test('edit: a VRF that is changed and changed back keeps the leak of that VRF', async () => {
    const p = await dialog({ leaked: true, replies: { 'add-subnet-leak': { success: true, count: 0 } } });
    await p.change('edit-vlan-vrf', { value: 'storage' });
    await p.change('edit-vlan-vrf', { value: 'exit' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.equal(p.posts('update-vlan')[0].vrf, 'exit');
    assert.deepEqual(p.posts('remove-subnet-leak'), []);
    assert.ok(!p.html().includes('Leaking'), p.html());
});

// ---- which VRFs a leak reaches, and what the results say -----------------------

// infra and red<1> import from exit through IMPORT_X, tenant9 through IMPORT_Y
const SHARED_TARGETS = { success: true, leaking_map: { exit: [
    { target_vrf: 'infra', route_map: 'IMPORT_X' }, { target_vrf: 'red<1>', route_map: 'IMPORT_X' },
    { target_vrf: 'tenant9', route_map: 'IMPORT_Y' }] } };

test('edit: a new leak names every VRF behind the route-map, as text', async () => {
    const p = await dialog({ replies: { 'get-leaking-targets': SHARED_TARGETS } });
    await p.change('edit-vlan-leaking-enabled', { checked: true });
    await p.change('edit-vlan-leak-target-vrf', { value: 'infra' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('add-subnet-leak'), [{ subnet: '10.50.0.0/24', route_map: 'IMPORT_X' }]);
    assert.ok(p.html().includes('<p><strong>Leaking:</strong> 10.50.0.0/24 → infra, red&lt;1&gt; (2 device(s))</p>'), p.html());
});

test('edit: another target behind the same route-map is reported as not changed', async () => {
    const p = await dialog({ leaked: true, replies: { 'get-leaking-targets': SHARED_TARGETS } });
    assert.equal(p.element('edit-vlan-leak-target-vrf').value, 'infra');
    await p.change('edit-vlan-leak-target-vrf', { value: 'red<1>' });
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual([p.posts('remove-subnet-leak'), p.posts('add-subnet-leak')], [[], []]);
    assert.ok(p.html().includes('<p style="color: #ffb74d;"><strong>Leak target not changed:</strong> infra and red&lt;1&gt; ' +
        'import through the same route-map IMPORT_X; 10.50.0.0/24 stays leaked to infra, red&lt;1&gt;.</p>'), p.html());
});

test('edit: the target shown is one the entry reaches from the VRF of the VLAN', async () => {
    // tenant2 imports from storage through a route-map of the same name: the
    // entry of this VLAN (VRF exit) reaches infra only
    const leakedSubnets = { '10.50.0.0/24': { target_vrf: 'tenant2', target_vrfs: ['infra', 'tenant2'], route_map: 'IMPORT_X',
        target_sources: { infra: ['exit'], tenant2: ['storage'] } } };
    const p = open({ 'get-vrfs': { success: true, vrfs: VRFS }, 'get-leaking-targets': targetsReply('IMPORT_X'),
        'add-subnet-leak': { success: true, count: 0 } });
    p.seed({ vlanProfiles: PROFILES, leakedSubnets });
    await p.run('editVlan("VLAN_NEW")');
    await settle();
    assert.equal(p.element('edit-vlan-leaking-enabled').checked, true);
    assert.equal(p.element('edit-vlan-leak-target-vrf').value, 'infra');
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('remove-subnet-leak'), []);
    assert.ok(!p.html().includes('Leak'), p.html());
});

test('edit: an entry that reaches no VRF from this VRF shows no target and is left alone', async () => {
    const leakedSubnets = { '10.50.0.0/24': { target_vrf: 'tenant2', target_vrfs: ['tenant2'], route_map: 'IMPORT_Z',
        target_sources: { tenant2: ['storage'] } } };
    const p = open({ 'get-vrfs': { success: true, vrfs: VRFS }, 'get-leaking-targets': targetsReply('IMPORT_Y') });
    p.seed({ vlanProfiles: PROFILES, leakedSubnets });
    await p.run('editVlan("VLAN_NEW")');
    await settle();
    assert.equal(p.element('edit-vlan-leak-target-vrf').value, '');
    await p.run('saveVlanEdit()');
    await settle();
    assert.deepEqual(p.posts('remove-subnet-leak'), []);
    assert.deepEqual(p.posts('add-subnet-leak'), []);
    assert.ok(!p.html().includes('undefined'), p.html());
});

test('delete: every leaked subnet of a profile with several VLANs is named', async () => {
    const multi = { vlan_id: '700', vlan_count: 2, description: '', vrf: 'exit', ip: '10.7.0.1/24',
        vlans: { 700: { vrf: 'exit', ip: '10.7.0.1/24' }, 701: { vrf: 'exit', ip: '10.7.1.1/24' },
            702: { vrf: 'storage', ip: '10.7.2.1/24' } } };
    const entry = sources => ({ target_vrf: 'blue', target_vrfs: ['blue'], route_map: 'IMPORT_X', target_sources: sources });
    const p = open({ 'get-vlan-report': { success: true, vlan_device_map: {} }, 'delete-vlan': { success: true } });
    // the entry of 702 is for a VRF blue does not import from
    p.seed({ vlanProfiles: { MULTI: multi }, leakedSubnets: {
        '10.7.1.0/24': entry({ blue: ['exit'] }), '10.7.2.0/24': entry({ blue: ['exit'] }) } });
    await p.run('confirmDeleteVlan("MULTI")');
    await settle();
    const note = p.element('delete-vlan-leak-note');
    assert.equal(note.style.display, 'block');
    assert.equal(note.textContent, 'Subnet 10.7.1.0/24 of this VLAN is leaked to blue (prefix-list IMPORT_X). ' +
        'Deleting the profile does not remove a leak. Remove the entries from the device policies by hand after the delete.');
    await p.run('deleteVlan()');
    await settle();
    assert.ok(p.html().includes('Note: the leak was not removed. Subnet 10.7.1.0/24 is still in prefix-list IMPORT_X ' +
        '(leaked to blue). Remove the entry from the device policies by hand'), p.html());
});
