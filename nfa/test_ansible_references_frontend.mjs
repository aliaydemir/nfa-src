import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// VRF Report and Fabric Config, when the backend refuses to assign, remove or
// delete something that is still in use: the page shows the reason (and the
// reference list of a refused VRF delete) as text, keeps its success messages,
// and Fabric Config sends the VRF name it was asked to remove. The pages'
// inline scripts run in node:vm.

const inline = file => fs.readFileSync(new URL('../html/' + file, import.meta.url), 'utf8')
    .match(/<script>([\s\S]*?)<\/script>/)[1];
const settle = () => new Promise(resolve => setImmediate(resolve));

class Element {
    constructor() {
        this.value = ''; this.textContent = ''; this.innerHTML = ''; this.style = {}; this.disabled = false;
        this.dataset = {};
        this.classList = { add() {}, remove() {}, contains: () => false };
    }
    addEventListener() {}
}

// respond(call) answers every fetch; checked are the values of the ticked
// checkboxes any querySelectorAll returns.
function harness(file, respond, checked = []) {
    const elements = new Map(), alerts = [], calls = [], modals = [], events = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element());
        return elements.get(id);
    };
    const context = vm.createContext({
        console, URLSearchParams, setTimeout,
        alert: text => alerts.push(String(text)),
        // init() returns before it loads anything
        NFAAuth: { check: async () => false, isAdmin: () => false },
        window: { location: { search: '' }, open() {} },
        document: {
            getElementById: element, addEventListener() {}, body: new Element(),
            querySelector: selector => element('qs:' + selector),
            querySelectorAll(selector) {
                if (selector !== 'input[name="assign-vrf-devices"]') return checked.map(value => ({ value, dataset: {} }));
                const had = Object.values(vm.runInContext('vrfData', context)).flatMap(vrf => vrf.devices);
                return [...new Set([...had, ...checked])].map(value => ({ value, checked: checked.includes(value), defaultChecked: had.includes(value) }));
            },
        },
        fetch: async (url, options = {}) => {
            const call = { action: new URL(url, 'http://nfa.test').searchParams.get('action'),
                body: options.body ? JSON.parse(options.body) : null };
            if (call.body?.devices) {    // one request for many devices, an answer for each
                const { devices, ...rest } = call.body;
                const results = devices.map(device => {
                    calls.push({ ...call, body: { device, ...rest } });
                    return { ...respond(calls.at(-1)), device };
                });
                return { ok: true, status: 200, json: async () => ({ success: results.every(r => r.success), results }) };
            }
            calls.push(call);
            return { ok: true, status: 200, json: async () => respond(call) };
        },
        recordModal: (title, content, type) => modals.push({ title, content, type }),
        recordEvent: name => events.push(name),
    });
    vm.runInContext(inline(file), context);
    const run = code => vm.runInContext(code, context);
    return { element, alerts, calls, modals, events, run };
}

// Fabric Config with a device selected; the output modal and the refresh /
// close helpers are recorded instead of touching the DOM.
function fabricConfig(respond, checked = []) {
    const page = harness('fabric-config.html', respond, checked);
    page.run(`
        selectedDevice = 'leaf-a';
        showOutputModal = (title, content, type) => recordModal(title, content, type);
        selectDevice = async () => recordEvent('selectDevice');
        closeAssignVrfModal = () => recordEvent('closeAssignVrfModal');
        closeInterfaceEditModal = () => recordEvent('closeInterfaceEditModal');
    `);
    return page;
}

const REFUSED_DELETE = {
    success: false,
    error: 'Cannot delete VRF red: it is still referenced on 2 device(s). Remove these references first, then delete the VRF.',
    in_use: [
        { device: 'edge-a', ref: 'vlan_profiles.VLAN_TRANSIT VLAN 2002' },
        { device: 'leaf-a', ref: 'vlan_unique.servers VLAN 102' },
    ],
};
const REFUSED_UNASSIGN = {
    success: false,
    error: 'Cannot remove VRF blue from tor-a: it is still referenced by dhcp_relay[0]. Remove these references first, then remove the VRF.',
    in_use: [{ device: 'tor-a', ref: 'dhcp_relay[0]' }],
};
const UNDEFINED_VRF = 'VRF "blue" is not defined on any device (it may have been deleted). Reload the page and try again.';
const MARKUP = { success: false, error: 'Cannot remove <b>x</b>' };

// ---- VRF Report ---------------------------------------------------------

test('VRF Report lists what still references a VRF when the global delete is refused', async () => {
    const page = harness('vrf-report.html', call => {
        assert.equal(call.action, 'delete-vrf-global');
        return REFUSED_DELETE;
    });
    page.run(`deletingVrfName = 'red'`);
    page.element('delete-vrf-confirm-input').value = 'red';
    await page.run('confirmDelete()');
    assert.deepEqual(page.alerts, [
        'Error: ' + REFUSED_DELETE.error + '\n\nStill referenced by:'
        + '\n- edge-a: vlan_profiles.VLAN_TRANSIT VLAN 2002'
        + '\n- leaf-a: vlan_unique.servers VLAN 102',
    ]);
    // nothing was deleted, so the page does not reload its data
    assert.deepEqual(page.calls.map(c => c.action), ['delete-vrf-global']);
});

test('VRF Report caps a long reference list', async () => {
    const in_use = Array.from({ length: 34 }, (_, i) => ({ device: `leaf-${i}`, ref: 'interface swp1' }));
    const page = harness('vrf-report.html', () => ({ ...REFUSED_DELETE, in_use }));
    page.run(`deletingVrfName = 'red'`);
    page.element('delete-vrf-confirm-input').value = 'red';
    await page.run('confirmDelete()');
    const lines = page.alerts[0].split('\n');
    assert.equal(lines.filter(l => l.startsWith('- ')).length, 30);
    assert.equal(lines.at(-1), '... and 4 more');
});

test('VRF Report keeps the success message of a global delete', async () => {
    const page = harness('vrf-report.html', call => call.action === 'delete-vrf-global'
        ? { success: true, devices_updated: ['leaf-a', 'leaf-b'], leaking_removed: true }
        : { success: true, vrfs: {}, profiles: [], devices: {} });
    page.run(`deletingVrfName = 'red'`);
    page.element('delete-vrf-confirm-input').value = 'red';
    await page.run('confirmDelete()');
    assert.equal(page.alerts[0],
        'VRF "red" deleted successfully!\n\nRemoved from 2 device(s)\nLeaking references also cleaned up.');
});

test('VRF Report shows why a device could not be unticked in the assign dialog', async () => {
    const page = harness('vrf-report.html', call => {
        if (call.action === 'unassign-vrf') {
            return call.body.device === 'tor-a' ? REFUSED_UNASSIGN : { success: true };
        }
        return { success: true, vrfs: {}, profiles: [], devices: {} };
    }, ['leaf-a']);
    page.run(`vrfData = { blue: { devices: ['leaf-a', 'tor-a', 'edge-a'] } }; assigningVrfName = 'blue'`);
    await page.run('assignVrfToDevices()');
    assert.equal(page.alerts[0], 'Some operations failed:\nRemove tor-a: ' + REFUSED_UNASSIGN.error);
});

test('VRF Report shows why a device could not be ticked in the assign dialog', async () => {
    const page = harness('vrf-report.html', call => {
        if (call.action === 'assign-vrfs') {
            return call.body.device === 'leaf-b'
                ? { success: false, error: UNDEFINED_VRF } : { success: true, added: ['blue'] };
        }
        return { success: true, vrfs: {}, profiles: [], devices: {} };
    }, ['leaf-a', 'leaf-b', 'leaf-c']);
    page.run(`
        loadData = () => recordEvent('loadData');
        vrfData = { blue: { devices: ['leaf-a'] } }; assigningVrfName = 'blue';
    `);
    await page.run('assignVrfToDevices()');
    assert.deepEqual(page.calls.map(c => [c.action, c.body]), [
        ['assign-vrfs', { device: 'leaf-b', vrfs: ['blue'] }],
        ['assign-vrfs', { device: 'leaf-c', vrfs: ['blue'] }],
    ]);
    assert.deepEqual(page.alerts, ['Some operations failed:\nAdd leaf-b: ' + UNDEFINED_VRF]);
    // the table is reloaded, so a VRF that was deleted elsewhere disappears
    assert.deepEqual(page.events, ['loadData']);
});

test('VRF Report keeps the message of a successful assign dialog', async () => {
    const page = harness('vrf-report.html', call => call.action === 'assign-vrfs'
        ? { success: true, added: ['blue'] } : { success: true, vrfs: {}, profiles: [], devices: {} },
    ['leaf-a', 'leaf-b', 'leaf-c']);
    page.run(`vrfData = { blue: { devices: ['leaf-a'] } }; assigningVrfName = 'blue'`);
    await page.run('assignVrfToDevices()');
    assert.equal(page.alerts[0], 'VRF "blue" updated:\n+ Added to 2 device(s)\n- Removed from 0 device(s)');
});

test('VRF Report shows why a VRF could not be removed from one device', async () => {
    const page = harness('vrf-report.html', () => REFUSED_UNASSIGN);
    page.run(`removeVrfName = 'blue'; removeDeviceName = 'tor-a'`);
    await page.run('confirmRemoveSingle()');
    assert.deepEqual(page.alerts, ['Error: ' + REFUSED_UNASSIGN.error]);
    assert.deepEqual(page.calls.map(c => [c.action, c.body]),
        [['unassign-vrf', { device: 'tor-a', vrf: 'blue' }]]);
});

// ---- Fabric Config ------------------------------------------------------

test('Fabric Config lists the references of a refused global delete as text, not markup', async () => {
    const page = fabricConfig(() => ({
        ...REFUSED_DELETE,
        in_use: [{ device: 'leaf<1>', ref: 'interface <img src=x>' }],
    }));
    page.run(`deletingVrfName = 'red'`);
    await page.run('executeDeleteVrf()');
    assert.equal(page.modals.length, 1);
    assert.equal(page.modals[0].title, 'Error');
    assert.equal(page.modals[0].type, 'error');
    assert.ok(page.modals[0].content.includes(REFUSED_DELETE.error));
    assert.ok(page.modals[0].content.includes('Still referenced by:'));
    assert.ok(page.modals[0].content.includes('leaf&lt;1&gt;: interface &lt;img src=x&gt;'));
    assert.ok(!page.modals[0].content.includes('<img'));
    assert.deepEqual(page.events, []);
});

test('Fabric Config names the files in which a VRF deleted everywhere is still defined', async () => {
    // VRF Report said it. Here it was "deleted", and "No devices were using this VRF" for one that comes from a group
    const warning = 'VRF is still defined in group_vars/<pod>/vrfs.yaml, which this did not change; leaking references were kept.';
    for (const [more, type] of [[{ warning }, 'warning'], [{}, 'success']]) {
        const page = fabricConfig(() => ({ success: true, devices_updated: [], leaking_removed: false, ...more }));
        page.run(`deletingVrfName = 'red'`);
        await page.run('executeDeleteVrf()');
        assert.equal(page.modals[0].type, type);
        assert.equal(page.modals[0].content.includes('⚠ VRF is still defined in group_vars/&lt;pod&gt;/vrfs.yaml, which'), type === 'warning');
        assert.equal(page.modals[0].content.includes('No devices were using this VRF'), type === 'success');
    }
});

test('Fabric Config caps the reference list of a refused global delete', async () => {
    const in_use = Array.from({ length: 34 }, (_, i) => ({ device: `leaf-${i}`, ref: 'interface swp1' }));
    const page = fabricConfig(() => ({ ...REFUSED_DELETE, in_use }));
    page.run(`deletingVrfName = 'red'`);
    await page.run('executeDeleteVrf()');
    assert.equal(page.modals[0].content.split('<br>').filter(l => l.includes(': interface swp1')).length, 30);
    assert.ok(page.modals[0].content.includes('<br>... and 4 more</div>'));
});

test('Fabric Config keeps the Assign VRFs dialog open and shows the refusal as text', async () => {
    const refusal = 'Nothing was assigned to leaf-a. VRF blue holds device-specific values on every device '
        + 'that has it (src: lo <img src=x onerror=1>). Add the VRF to leaf-a.yaml in Fabric Editor with '
        + 'the values of this device.';
    const page = fabricConfig(() => ({ success: false, error: refusal, refused: ['...'] }), ['blue']);
    await page.run('assignVrfs()');
    assert.deepEqual(page.calls.map(c => [c.action, c.body]),
        [['assign-vrfs', { device: 'leaf-a', vrfs: ['blue'] }]]);
    assert.equal(page.modals.length, 1);
    assert.equal(page.modals[0].title, 'Error');
    assert.ok(page.modals[0].content.includes('(src: lo &lt;img src=x onerror=1&gt;)'));
    assert.ok(!page.modals[0].content.includes('<img'));
    // nothing was assigned: the dialog stays open and the device is not reloaded
    assert.deepEqual(page.events, []);
    assert.equal(page.element('btn-assign-vrfs').textContent, 'Assign Selected');
    assert.equal(page.element('btn-assign-vrfs').disabled, false);
});

test('Fabric Config keeps the message of a successful Assign VRFs', async () => {
    const page = fabricConfig(() => ({ success: true, added: ['blue'] }), ['blue']);
    await page.run('assignVrfs()');
    assert.deepEqual(page.events, ['closeAssignVrfModal', 'selectDevice']);
    assert.equal(page.modals[0].title, 'VRFs Assigned');
    assert.ok(page.modals[0].content.includes('✓ 1 VRF(s) assigned to leaf-a'));
    assert.ok(page.modals[0].content.includes('Run <strong>Generate</strong>, then <strong>Deploy</strong>, to apply changes.'));
});

test('Fabric Config sends the VRF it was asked to remove from the device', async () => {
    const page = fabricConfig(() => ({ success: true, leaking_removed: false, remaining_devices: 3 }));
    page.run(`confirmUnassignVrf('blue')`);
    await page.run('confirmUnassignVrfAction()');
    assert.deepEqual(page.calls.map(c => [c.action, c.body]),
        [['unassign-vrf', { device: 'leaf-a', vrf: 'blue' }]]);
    assert.deepEqual(page.events, ['selectDevice']);
    assert.equal(page.modals[0].title, 'VRF Removed');
    assert.ok(page.modals[0].content.includes('"blue" removed from leaf-a'));
});

test('Fabric Config shows a refused removal as text and reports no success', async () => {
    const cases = [
        ['unassign-vrf', `confirmUnassignVrf('blue'); confirmUnassignVrfAction()`],
        ['unassign-vlan', `unassignVlan('VLAN_20')`],
        ['delete-subinterface', `executeDeleteInterface('swp1.100', 'subif')`],
    ];
    for (const [action, code] of cases) {
        const page = fabricConfig(() => MARKUP);
        await page.run(code);
        await settle();
        assert.deepEqual(page.calls.map(c => c.action), [action]);
        assert.equal(page.modals.length, 1, action);
        assert.equal(page.modals[0].title, 'Error', action);
        assert.ok(page.modals[0].content.includes('Cannot remove &lt;b&gt;x&lt;/b&gt;'), action);
        assert.ok(!page.modals[0].content.includes('<b>'), action);
        // the device is not reloaded: nothing changed
        assert.deepEqual(page.events, [], action);
    }
});
