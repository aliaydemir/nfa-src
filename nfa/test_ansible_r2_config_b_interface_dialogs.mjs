import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, interface / sub-interface / EVPN-MH dialogs, run from the
// page's own script in a node vm:
// - Bond Member mode posts nothing until a bond is chosen.
// - Create Subinterface marks its request as a create (the server refuses an
//   existing sub-interface instead of overwriting it); Edit does not.
// - Create Subinterface offers the parents Fabric Exit offers: the sNN ports
//   of a broken-out port instead of the port itself, and no bond members.
//   A port with breakout 1x is not split and stays in the list.
// - A refused EVPN-MH delete shows the server text.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
const exitPage = fs.readFileSync(new URL('../html/fabric-exit.html', import.meta.url), 'utf8');

const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, '&');
// The <select> elements of the page, with their static options
const SELECTS = new Map([...page.matchAll(/<select id="([^"]+)"([^>]*)>([\s\S]*?)<\/select>/g)]
    .map(m => [m[1], { multiple: /\smultiple\b/.test(m[2]), markup: m[3] }]));

class Option {
    constructor(value = '', selected = false, text = '') {
        this.value = value; this.selected = selected; this.textContent = text; this.style = {}; this.attributes = {};
    }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    remove() { this.select.options.splice(this.select.options.indexOf(this), 1); }
}

class Element {
    constructor(id) {
        this.id = id; this.text = ''; this.html = ''; this.textContent = ''; this.style = {}; this.dataset = {};
        this.checked = false; this.disabled = false; this.options = null;
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
        if (SELECTS.has(id)) {
            this.multiple = SELECTS.get(id).multiple; this.options = []; this.innerHTML = SELECTS.get(id).markup;
        }
    }
    get innerHTML() { return this.html; }
    // Like a browser, replacing the markup of a select rebuilds its options: only
    // those marked selected stay selected, and a single select shows its first one
    set innerHTML(html) {
        this.html = String(html);
        if (!this.options) return;
        this.options = [...this.html.matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)/g)]
            .map(m => Object.assign(new Option(decode(m[1]), /\sselected\b/.test(m[2]), decode(m[3])), { select: this }));
        if (!this.multiple && this.options.length && !this.options.some(o => o.selected)) this.options[0].selected = true;
    }
    get value() {
        if (!this.options) return this.text;
        const selected = this.options.find(o => o.selected);
        return selected ? selected.value : '';
    }
    // Assigning a value no option has leaves nothing selected
    set value(value) {
        if (!this.options) { this.text = String(value); return; }
        let found = false;
        for (const option of this.options) { option.selected = !found && option.value === String(value); found = found || option.selected; }
    }
    get selectedOptions() { return this.options.filter(o => o.selected); }
    querySelector(selector) {
        const byValue = selector.match(/^option\[value="([^"]*)"\]$/);
        if (byValue) return this.options.find(o => o.value === byValue[1]) || null;
        const byAttribute = selector.match(/^option\[([a-z-]+)\]$/);
        return byAttribute ? (this.options.find(o => byAttribute[1] in o.attributes) || null) : null;
    }
    appendChild(option) { option.select = this; this.options.push(option); }
    addEventListener() {}
    reset() {}
    focus() {}
}

function harness(handler) {
    const elements = new Map(), calls = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element(id));
        return elements.get(id);
    };
    const context = vm.createContext({
        console: { error: () => {}, log: () => {} },
        URLSearchParams, setTimeout: () => 0,
        window: { location: { search: '' } },
        NFAAuth: { check: async () => false, isAdmin: () => true },
        document: { getElementById: element, createElement: () => new Option(), querySelectorAll: () => [],
            querySelector: () => null, addEventListener: () => {}, body: new Element('body') },
        fetch: async (url, options = {}) => {
            const query = new URL(url, 'http://nfa.test').searchParams;
            const call = { action: query.get('action'), hostname: query.get('hostname'),
                body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            const data = await handler(call);
            return { ok: true, status: 200, json: async () => data };
        },
    });
    vm.runInContext(script, context);
    return { context, element, calls, posts: () => calls.filter(c => c.body !== null) };
}

const DEVICE = 'leaf-01';
const PORT_PROFILES = { ACCESS_VLAN_102: { sw_port_mode: 'access', access_vlan: 102 } };
const BASE_CONFIG = {
    lo_ip: '10.0.0.1/32',
    vrfs: { default: {}, TENANT6: {}, EDGE: {} },
    interfaces: { swp1: { description: 'server-01', sw_port_profile: 'ACCESS_VLAN_102' } },
};

// A page with the device loaded; every write action answers results[action] or success
async function open(config = BASE_CONFIG, results = {}) {
    const p = harness(call => {
        if (call.action === 'get-device') {
            return { success: true, config, device_info: { hostname: DEVICE, group: 'leaf', ip: null },
                port_profiles: PORT_PROFILES, vlan_to_vrf: {}, vlan_profiles: {}, vxlan_int_mapping: {} };
        }
        if (call.action === 'get-all-leaked-subnets') return { success: true, leaked_subnets: {} };
        return results[call.action] || { success: true };
    });
    await p.context.selectDevice(DEVICE);
    return p;
}

const cfg = config => encodeURIComponent(JSON.stringify(config));
const value = (p, id) => p.element(id).value;
const optionValues = (p, id) => p.element(id).options.map(o => o.value);
const outputText = p => p.element('output-modal-content').innerHTML.replace(/<[^>]+>/g, '').replace(/\s+/g, ' ');
const bodies = (p, action) => p.posts().filter(c => c.action === action).map(c => c.body);

// ---- bond member mode -------------------------------------------------------

test('Bond Member mode without a chosen bond posts nothing and says why', async () => {
    const p = await open({ ...BASE_CONFIG, bonds: { bond1: { bond_members: [] } } });
    p.context.openInterfaceEditModal('swp1', 'ACCESS_VLAN_102', 'server-01', '', cfg(BASE_CONFIG.interfaces.swp1));
    p.element('interface-edit-mode').value = 'bond-member';
    p.context.onInterfaceModeChange();
    assert.deepEqual(optionValues(p, 'interface-edit-bond-select'), ['', 'bond1']);
    assert.equal(value(p, 'interface-edit-bond-select'), '');
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), []);
    assert.equal(outputText(p), 'Select a bond first. To take the port out of a bond, switch the mode to L2 or L3.');
    assert.equal(p.element('output-modal-title').textContent, 'Error');
    // the form is still usable: no Saving... state is left behind
    assert.equal(p.element('btn-save-interface-edit').disabled, false);

    p.element('interface-edit-bond-select').value = 'bond1';
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp1', interface_type: 'bond-member', description: 'server-01',
        target_bond: 'bond1', previous_bond: '',
    }]);
});

test('a bond member that keeps its bond is still saved', async () => {
    const config = { ...BASE_CONFIG, interfaces: { swp5: { description: 'to_srv' } }, bonds: { bond1: { bond_members: ['swp5'] } } };
    const p = await open(config);
    p.context.openInterfaceEditModal('swp5', '', 'to_srv', 'bond1', cfg(config.interfaces.swp5));
    assert.equal(value(p, 'interface-edit-bond-select'), 'bond1');
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp5', interface_type: 'bond-member', description: 'to_srv',
        target_bond: 'bond1', previous_bond: 'bond1',
    }]);
});

// ---- Create Subinterface ------------------------------------------------------

function fillCreateSubif(p) {
    p.context.openCreateSubifModal();
    p.element('subif-parent').value = 'swp1';
    p.element('subif-id').value = '100';
    p.element('subif-vlan').value = '100';
    p.element('subif-ip').value = '192.0.2.9/29';
    p.element('subif-vrf').value = 'EDGE';
    p.element('subif-description').value = 'v100';
}

test('Create Subinterface marks its request as a create', async () => {
    const p = await open();
    fillCreateSubif(p);
    await p.context.saveCreateSubif();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp1.100', interface_type: 'subif', create: true, vlan_id: '100',
        ip: '192.0.2.9/29', vrf: 'EDGE', description: 'v100',
    }]);
    assert.match(outputText(p), /Subinterface swp1\.100 created successfully/);
});

test('a refused Create Subinterface shows the server text and no success message', async () => {
    const error = 'Subinterface swp1.100 already exists on leaf-01. Nothing was changed. ' +
        'To change it, open it from the interface list (Edit).';
    const p = await open(BASE_CONFIG, { 'update-interface': { success: false, error } });
    fillCreateSubif(p);
    await p.context.saveCreateSubif();
    assert.equal(outputText(p), 'Error: ' + error);
    assert.equal(p.element('output-modal-title').textContent, 'Error');
    assert.doesNotMatch(outputText(p), /created successfully/);
    assert.equal(p.element('create-subif-modal').classList.contains('visible'), true);
});

test('a sub-interface Edit does not carry the create flag', async () => {
    const p = await open();
    const sub = { vlan: 100, ip: '192.0.2.9/29', vrf: 'EDGE', description: 'v100', _isVlanSubInterface: true };
    p.context.openInterfaceEditModal('swp1.100', '', 'v100', '', cfg(sub));
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp1.100', interface_type: 'subif', description: 'v100',
        vlan_id: '100', ip: '192.0.2.9/29', vrf: 'EDGE', previous_bond: '',
    }]);
});

// getParentPorts() of the Fabric Exit page, which the Create Subinterface list follows
const exitParentPorts = vm.runInNewContext('(' + exitPage.slice(exitPage.indexOf('function getParentPorts(config)'),
    exitPage.indexOf('// <option> markup for getParentPorts() output')) + ')');

test('Create Subinterface offers the ports that can carry a sub-interface', async () => {
    const config = {
        ...BASE_CONFIG,
        bonds: { bond1: { bond_members: ['swp5'] }, bond2: {} },
        interfaces: { swp10: {}, swp1: { breakout: '2x' }, swp1s1: {}, swp1s0: {}, swp5: {},
            swp7: { sw_port_profile: 'ACCESS_VLAN_102' }, lo: {}, 'swp7.100': {}, eth0: {}, swp2: null },
    };
    const p = await open(config);
    p.context.openCreateSubifModal();
    const offered = optionValues(p, 'subif-parent');
    assert.deepEqual(offered, ['', 'swp1s0', 'swp1s1', 'swp2', 'swp7', 'swp10']);
    assert.deepEqual(offered.slice(1), [...exitParentPorts(config).device]);
});

test('Create Subinterface keeps a port whose breakout does not split it', async () => {
    // 1x is the unsplit mode: swp3 has no sNN ports and is the port itself.
    // update-interface accepts it as a parent and refuses the other three.
    const p = await open({ ...BASE_CONFIG, interfaces: { swp1: { breakout: '2x' }, swp1s0: {}, swp2: { breakout: '10x' },
        swp3: { breakout: '1x', lanes: 4 }, swp4: { breakout: 'disabled' }, swp5: { breakout: '1x100G' } } });
    p.context.openCreateSubifModal();
    assert.deepEqual(optionValues(p, 'subif-parent'), ['', 'swp1s0', 'swp3', 'swp5']);
    // Fabric Exit offers the same parents for an external peer
    assert.deepEqual([...exitParentPorts({ interfaces: { swp1: { breakout: '2x' }, swp1s0: {}, swp2: { breakout: '10x' },
        swp3: { breakout: '1x', lanes: 4 }, swp4: { breakout: 'disabled' }, swp5: { breakout: '1x100G' } } }).device],
        ['swp1s0', 'swp3', 'swp5']);
});

test('Create Subinterface on a device without bonds or breakouts lists its ports in port order', async () => {
    const p = await open({ ...BASE_CONFIG, interfaces: { swp10: {}, swp2: {}, swp1: {}, bond1: {}, vlan10: {} } });
    p.context.openCreateSubifModal();
    assert.deepEqual(optionValues(p, 'subif-parent'), ['', 'swp1', 'swp2', 'swp10']);
});

// ---- EVPN Multihoming ---------------------------------------------------------

test('a refused EVPN-MH delete shows the server text', async () => {
    const error = 'Cannot delete EVPN Multihoming on leaf-01: 2 bond(s) still carry an EVPN MH ID (bond_a, bond_<b>). ' +
        'Without EVPN Multihoming they would be generated as plain bonds with no Ethernet segment. ' +
        'Clear EVPN MH ID on these bonds first.';
    const p = await open({ ...BASE_CONFIG, vtep: true, evpn_mh: { sysmac: '44:38:39:ff:0a:00', df_preference: 10000 } },
        { 'delete-evpn-mh': { success: false, error, bonds: ['bond_a', 'bond_<b>'] } });
    await p.context.executeDeleteEvpnMh();
    assert.deepEqual(bodies(p, 'delete-evpn-mh'), [{ device: DEVICE }]);
    assert.equal(p.element('output-modal-title').textContent, 'Error');
    assert.equal(p.element('output-modal-content').innerHTML,
        '<div style="color: #ff6b6b;">Error: ' + error.replace('<b>', '&lt;b&gt;') + '</div>');
});
