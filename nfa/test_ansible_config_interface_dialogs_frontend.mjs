import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, interface / bond / EVPN-MH dialogs: a dialog opens in the mode
// the stored keys call for, a value its fixed option list does not offer stays
// selected, and an edit that does not touch a field posts the stored value back.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];

const decode = text => text.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'").replace(/&amp;/g, '&');
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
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
    return { context, element, calls, run: code => vm.runInContext(code, context),
        posts: () => calls.filter(c => c.body !== null) };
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

// ---- interface mode ---------------------------------------------------------

const ROUTED_V6 = { description: 'to_host_a', ipv6: '2001:db8:10:1::1/64', vrf: 'TENANT6', ipv6_nd: { state: true, mtu: 9000 } };

test('a routed port without an IPv4 address opens in L3 mode with its VRF', async () => {
    const p = await open();
    p.context.openInterfaceEditModal('swp10', '', 'to_host_a', '', cfg(ROUTED_V6));
    assert.equal(value(p, 'interface-edit-type'), 'l3');
    assert.equal(value(p, 'interface-edit-mode'), 'l3');
    assert.equal(value(p, 'interface-edit-ip'), '');
    assert.equal(value(p, 'interface-edit-vrf'), 'TENANT6');
    assert.equal(p.element('interface-edit-vrf-group').style.display, 'block');
    assert.equal(p.element('interface-edit-profile-group').style.display, 'none');

    p.element('interface-edit-description').value = 'to_host_a (rack 4)';
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp10', interface_type: 'l3', description: 'to_host_a (rack 4)',
        ip: '', vrf: 'TENANT6', previous_bond: '',
    }]);
});

test('each L3 key alone selects L3 mode', async () => {
    const p = await open();
    for (const config of [{ vrf: 'TENANT6' }, { ipv6: '2001:db8::1/64' }, { ipv6_nd: { state: true } }]) {
        p.context.openInterfaceEditModal('swp10', '', '', '', cfg(config));
        assert.equal(value(p, 'interface-edit-type'), 'l3', JSON.stringify(config));
    }
});

test('mode detection of the other port kinds is unchanged', async () => {
    const p = await open();
    const mode = (name, config, bond = '') => {
        p.context.openInterfaceEditModal(name, config.sw_port_profile || '', '', bond, cfg(config));
        return value(p, 'interface-edit-type');
    };
    assert.equal(mode('swp1', { sw_port_profile: 'ACCESS_VLAN_102' }), 'l2');
    assert.equal(mode('swp2', { description: 'spare' }), 'l2');
    assert.equal(mode('swp3', { ip: '192.0.2.1/31', vrf: 'EDGE' }), 'l3');
    assert.equal(mode('swp4', { subinterfaces: { 100: { vlan: 100, ip: '192.0.2.9/29' } } }), 'l3');
    assert.equal(mode('swp5', { vrf: 'EDGE' }, 'bond1'), 'bond-member');
    assert.equal(mode('swp11.100', { vlan: 100, ip: '192.0.2.9/29', _isVlanSubInterface: true }), 'subif');
});

test('a mode chosen and taken back keeps the VLAN profile, and no address of another port stays in the dialog', async () => {
    const p = await open();
    const mode = value => { p.element('interface-edit-mode').value = value; p.run('onInterfaceModeChange()'); };
    p.context.openInterfaceEditModal('swp50.700', '', '', '', cfg({ vlan: 700, ip: '10.70.0.1/30', _isVlanSubInterface: true }));
    p.context.closeInterfaceEditModal();
    p.context.openInterfaceEditModal('swp1', 'ACCESS_VLAN_102', 'server-01', '', cfg(BASE_CONFIG.interfaces.swp1));
    mode('l3');
    assert.deepEqual([value(p, 'interface-edit-ip'), value(p, 'interface-edit-vlan-id')], ['', '']);
    mode('l2');
    assert.equal(value(p, 'interface-edit-profile'), 'ACCESS_VLAN_102');
    p.context.openInterfaceEditModal('swp3', '', '', '', cfg({ ip: '192.0.2.1/31', vrf: 'EDGE' }));
    mode('l2'); mode('l3');
    assert.deepEqual([value(p, 'interface-edit-ip'), value(p, 'interface-edit-vrf')], ['192.0.2.1/31', 'EDGE']);
});

test('a note of the server is shown with the result', async () => {
    const p = await open(BASE_CONFIG, { 'update-interface': { success: true, warning: 'leaf-01 has no VLAN 102, which port profile ACCESS_VLAN_102 needs.' } });
    p.context.openInterfaceEditModal('swp1', 'ACCESS_VLAN_102', 'server-01', '', cfg(BASE_CONFIG.interfaces.swp1));
    await p.context.saveInterfaceEdit();
    assert.match(outputText(p), /Note: leaf-01 has no VLAN 102.*Run Generate, then Deploy/);
});

test('an access port save still posts L2 with its profile', async () => {
    const p = await open();
    p.context.openInterfaceEditModal('swp1', 'ACCESS_VLAN_102', 'server-01', '', cfg(BASE_CONFIG.interfaces.swp1));
    p.element('interface-edit-description').value = 'server-01 (moved)';
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp1', interface_type: 'l2', description: 'server-01 (moved)',
        profile: 'ACCESS_VLAN_102', previous_bond: '',
    }]);
    assert.match(outputText(p), /Run Generate, then Deploy, to apply changes\./);
});

test('a sub-interface edit shows and posts its own description', async () => {
    const p = await open();
    const sub = { description: 'fw transit v100', ip: '192.0.2.9/29', vrf: 'EDGE', vlan: 100, _isVlanSubInterface: true };
    p.context.openInterfaceEditModal('swp11.100', '', sub.description, '', cfg(sub));
    assert.equal(value(p, 'interface-edit-description'), 'fw transit v100');
    p.element('interface-edit-description').value = 'fw transit (edited)';
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp11.100', interface_type: 'subif', description: 'fw transit (edited)',
        vlan_id: '100', ip: '192.0.2.9/29', vrf: 'EDGE', previous_bond: '',
    }]);
});

test('a stored VRF the device does not define stays selected and is posted back', async () => {
    const p = await open();
    p.context.openInterfaceEditModal('swp3', '', 'to_fw', '', cfg({ description: 'to_fw', ip: '192.0.2.1/31', vrf: 'GONE' }));
    assert.deepEqual(optionValues(p, 'interface-edit-vrf'), ['', 'TENANT6', 'EDGE', 'GONE']);
    assert.equal(value(p, 'interface-edit-vrf'), 'GONE');
    assert.equal(p.element('interface-edit-vrf').options[3].textContent, 'GONE (not defined on this device)');
    await p.context.saveInterfaceEdit();
    assert.equal(bodies(p, 'update-interface')[0].vrf, 'GONE');

    // a VRF of the device, and no VRF at all, add no extra option
    p.context.openInterfaceEditModal('swp3', '', '', '', cfg({ ip: '192.0.2.1/31', vrf: 'EDGE' }));
    assert.deepEqual(optionValues(p, 'interface-edit-vrf'), ['', 'TENANT6', 'EDGE']);
    assert.equal(value(p, 'interface-edit-vrf'), 'EDGE');
    p.context.openInterfaceEditModal('swp3', '', '', '', cfg({ ip: '192.0.2.1/31' }));
    assert.deepEqual(optionValues(p, 'interface-edit-vrf'), ['', 'TENANT6', 'EDGE']);
    assert.equal(value(p, 'interface-edit-vrf'), '');
});

test('a stored port profile that is not defined stays selected and is posted back', async () => {
    const p = await open();
    p.context.openInterfaceEditModal('swp4', 'GHOST<1>', 'x', '', cfg({ description: 'x', sw_port_profile: 'GHOST<1>' }));
    assert.deepEqual(optionValues(p, 'interface-edit-profile'), ['', 'ACCESS_VLAN_102', 'GHOST<1>']);
    assert.equal(value(p, 'interface-edit-profile'), 'GHOST<1>');
    assert.equal(p.element('interface-edit-profile').options[2].textContent, 'GHOST<1> (not defined)');
    assert.match(p.element('interface-edit-profile').innerHTML, /<option value="GHOST&lt;1&gt;" selected>GHOST&lt;1&gt; \(not defined\)<\/option>/);
    await p.context.saveInterfaceEdit();
    assert.equal(bodies(p, 'update-interface')[0].profile, 'GHOST<1>');

    // the same select in the bond dialog
    p.context.openBondEditModal('bond9', 'GHOST', '', cfg({ bond_members: ['swp9'], sw_port_profile: 'GHOST' }));
    assert.equal(value(p, 'interface-edit-profile'), 'GHOST');
    await p.context.saveInterfaceEdit();
    assert.equal(bodies(p, 'update-interface')[1].profile, 'GHOST');

    // a defined profile, and no profile at all, add no extra option
    p.context.openInterfaceEditModal('swp1', 'ACCESS_VLAN_102', '', '', cfg(BASE_CONFIG.interfaces.swp1));
    assert.deepEqual(optionValues(p, 'interface-edit-profile'), ['', 'ACCESS_VLAN_102']);
    assert.equal(value(p, 'interface-edit-profile'), 'ACCESS_VLAN_102');
    p.context.openInterfaceEditModal('swp5', '', '', '', cfg({}));
    assert.deepEqual(optionValues(p, 'interface-edit-profile'), ['', 'ACCESS_VLAN_102']);
    assert.equal(value(p, 'interface-edit-profile'), '');
});

// ---- stored values the fixed option lists do not offer ----------------------

const MH = { sysmac: '44:38:39:ff:0a:00', df_preference: 20000 };
const submit = { preventDefault() {} };

test('EVPN-MH Edit keeps a DF preference the list does not offer', async () => {
    const p = await open({ ...BASE_CONFIG, vtep: true, evpn_mh: MH });
    p.context.openEvpnMhModal(true);
    assert.deepEqual(optionValues(p, 'evpn-mh-df-preference'), ['50000', '40000', '10000', '20000']);
    assert.equal(value(p, 'evpn-mh-df-preference'), '20000');
    assert.equal(p.element('evpn-mh-df-preference').options[3].textContent, '20000 (current value)');

    // opening Edit again does not add the option twice
    p.context.openEvpnMhModal(true);
    assert.deepEqual(optionValues(p, 'evpn-mh-df-preference'), ['50000', '40000', '10000', '20000']);

    await p.context.saveEvpnMh(submit);
    assert.deepEqual(bodies(p, 'save-evpn-mh'), [{ device: DEVICE, evpn_mh: { sysmac: '44:38:39:ff:0a:00', df_preference: 20000 } }]);
});

test('EVPN-MH Create after such an Edit offers the fixed list with the default', async () => {
    const p = await open({ ...BASE_CONFIG, vtep: true, evpn_mh: MH });
    p.context.openEvpnMhModal(true);
    p.context.openEvpnMhModal(false);
    assert.deepEqual(optionValues(p, 'evpn-mh-df-preference'), ['50000', '40000', '10000']);
    assert.equal(value(p, 'evpn-mh-df-preference'), '50000');
    assert.equal(value(p, 'evpn-mh-sysmac'), '44:38:39:ff:XX:XX');
});

test('EVPN-MH Edit with a listed DF preference adds no option, a missing one shows "Not set"', async () => {
    let p = await open({ ...BASE_CONFIG, vtep: true, evpn_mh: { ...MH, df_preference: 40000 } });
    p.context.openEvpnMhModal(true);
    assert.deepEqual(optionValues(p, 'evpn-mh-df-preference'), ['50000', '40000', '10000']);
    assert.equal(value(p, 'evpn-mh-df-preference'), '40000');

    // no df_preference stored: the role renders none, and an untouched save posts none
    p = await open({ ...BASE_CONFIG, vtep: true, evpn_mh: { sysmac: MH.sysmac } });
    p.context.openEvpnMhModal(true);
    assert.deepEqual(optionValues(p, 'evpn-mh-df-preference'), ['50000', '40000', '10000', '']);
    assert.equal(value(p, 'evpn-mh-df-preference'), '');
    await p.context.saveEvpnMh(submit);
    assert.deepEqual(bodies(p, 'save-evpn-mh'), [{ device: DEVICE, evpn_mh: { sysmac: MH.sysmac } }]);
});

test('breakout Edit keeps a value the list does not offer', async () => {
    const p = await open();
    p.context.openBreakoutEditModal('swp1', '8x', '');
    assert.equal(value(p, 'interface-edit-breakout'), '8x');
    assert.equal(optionValues(p, 'interface-edit-breakout').length, 9);
    assert.equal(p.element('interface-edit-breakout').options[8].textContent, '8x (current value)');
    p.element('interface-edit-description').value = 'to spines';
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'swp1', interface_type: 'breakout', description: 'to spines', breakout: '8x',
    }]);

    // the next port with a listed value sees the fixed list only
    p.context.openBreakoutEditModal('swp3', '2x', '');
    assert.equal(value(p, 'interface-edit-breakout'), '2x');
    assert.deepEqual(optionValues(p, 'interface-edit-breakout'), ['', '2x', '4x', '4x25G', '4x10G', '2x50G', '2x100G', '4x100G']);
});

test('choosing No Breakout on purpose still posts an empty value', async () => {
    const p = await open();
    p.context.openBreakoutEditModal('swp1', '8x', '');
    p.element('interface-edit-breakout').value = '';
    await p.context.saveInterfaceEdit();
    assert.equal(bodies(p, 'update-interface')[0].breakout, '');
});

// ---- bonds --------------------------------------------------------------------

function fillCreateBond(p, name, mhId = '') {
    p.context.openCreateBondModal();
    p.element('bond-name').value = name;
    p.element('bond-mh-id').value = mhId;
}

test('a created bond is announced with the members-before-Deploy hint', async () => {
    const p = await open();
    fillCreateBond(p, 'bond_srv01', '3');
    await p.context.saveCreateBond();
    assert.deepEqual(bodies(p, 'create-bond'), [{
        device: DEVICE, bond_name: 'bond_srv01', profile: '', evpn_mh_id: '3', bond_mode: 'lacp',
        lacp_bypass: false, description: '',
    }]);
    assert.match(outputText(p), /Bond bond_srv01 created successfully/);
    assert.match(outputText(p), /This bond has no member interfaces yet\./);
    assert.match(outputText(p), /before you run Deploy: a bond without members fails config validation\./);
    assert.doesNotMatch(outputText(p), /Then assign interfaces/);
});

test('a refused bond shows the server text and keeps the dialog open', async () => {
    const error = 'EVPN MH ID 1 is already used by bond bond_srv01 on this device';
    const p = await open(BASE_CONFIG, { 'create-bond': { success: false, error } });
    fillCreateBond(p, 'bond_srv02', '1');
    await p.context.saveCreateBond();
    assert.match(outputText(p), new RegExp('Error: ' + error));
    assert.equal(p.element('output-modal-title').textContent, 'Error');
    assert.equal(p.element('create-bond-modal').classList.contains('visible'), true);
});

test('a bond saved without members gets the hint, one with members the Deploy line', async () => {
    const p = await open();
    const bond = { bond_members: ['swp1', 'swp2'], evpn_mh_id: 4, lacp_bypass: true, bond_mode: 'active' };
    p.context.openBondEditModal('bond_srv01', '', 'srv', cfg(bond));
    await p.context.saveInterfaceEdit();
    // exactly the keys of the form: bond_mode is not one of them
    assert.deepEqual(bodies(p, 'update-interface'), [{
        device: DEVICE, interface_name: 'bond_srv01', interface_type: 'bond', description: 'srv', profile: '',
        bond_members: ['swp1', 'swp2'], evpn_mh_id: '4', lacp_bypass: true,
    }]);
    assert.match(outputText(p), /Bond bond_srv01 updated successfully/);
    assert.match(outputText(p), /Run Generate, then Deploy, to apply changes\./);
    assert.doesNotMatch(outputText(p), /no member interfaces/);

    p.context.openBondEditModal('bond_srv01', '', 'srv', cfg(bond));
    p.element('interface-edit-members').value = '';
    await p.context.saveInterfaceEdit();
    assert.deepEqual(bodies(p, 'update-interface')[1].bond_members, []);
    assert.match(outputText(p), /This bond has no member interfaces yet\./);
    assert.doesNotMatch(outputText(p), /Run Generate, then Deploy, to apply changes\./);
});

test('the bond forms state the limits the server enforces', () => {
    assert.doesNotMatch(page, /interface-edit-bond-mode/);
    assert.match(page, /<input type="text" id="bond-name" maxlength="15"/);
    assert.match(page, /<input type="number" id="bond-mh-id" min="1" max="16777215"/);
    assert.match(page, /<input type="number" id="interface-edit-mh-id" min="1" max="16777215"/);
});
