import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, DHCP relay dialog: the table shows what the role renders for
// an entry with named server groups, Edit refuses entries the form cannot
// show, an untouched Edit posts the stored values back, and the upstream is
// derived from the vxlan_int that is in effect for the device.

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

const DEVICE = 'tor-01';
const SVI_PROFILES = {
    P_BMC_A: { vlan_id: '101', vlan_count: 1, vrf: 'MGMT', vlans: { 101: { vrf: 'MGMT' } } },
    P_BMC_B: { vlan_id: '102', vlan_count: 1, vrf: 'MGMT', vlans: { 102: { vrf: 'MGMT' } } },
};
const GROUPED_RELAY = {
    vrf: 'MGMT', giaddr: { MGMT: { address: '192.0.2.31' } }, source_ip: 'giaddress',
    server_groups: {
        bmc_servers: { interfaces: ['vlan101', 'vlan102'], servers: ['198.51.100.10', '198.51.100.11'], upstream: ['vlan4001_l3'] },
        console_servers: { interfaces: ['vlan104'], servers: ['198.51.100.20'], upstream: ['vlan4001_l3'] },
    },
};
const FLAT_RELAY = {
    vrf: 'MGMT', interfaces: ['vlan101', 'vlan104'], servers: ['198.51.100.10'],
    upstream: ['vlan4001_l3', 'swp51'], giaddr: 'MGMT', source_ip: 'giaddress',
};

// get-device reply: the host defines its own vxlan_int, the group-level mapping knows another VRF only
function deviceReply(configOverrides = {}, replyOverrides = {}) {
    return {
        success: true,
        config: { lo_ip: '10.0.0.31/32', vlan_templates: ['P_BMC_A', 'P_BMC_B'], vrfs: { MGMT: { l3vni: 60000 } },
            vxlan_int: { MGMT: 4001 }, ...configOverrides },
        device_info: { hostname: DEVICE, group: 'tor', ip: '192.0.2.11' },
        port_profiles: {}, vlan_to_vrf: {}, vlan_profiles: SVI_PROFILES, vxlan_int_mapping: { RED: '4999' },
        ...replyOverrides,
    };
}

async function open(reply, saveResult = { success: true, message: 'DHCP relay saved' }) {
    const p = harness(call => {
        if (call.action === 'get-device') return reply;
        if (call.action === 'get-all-leaked-subnets') return { success: true, leaked_subnets: {} };
        if (call.action === 'save-dhcp-relay') return saveResult;
        throw new Error('Unexpected action: ' + call.action);
    });
    await p.context.selectDevice(DEVICE);
    return p;
}

const relayRow = html => {
    const table = html.slice(html.indexOf('DHCP Relay ('));
    const row = table.slice(table.indexOf('<tbody>'), table.indexOf('</tr>', table.indexOf('<tbody>')));
    return [...row.matchAll(/<td>([\s\S]*?)<\/td>/g)].map(m => m[1].replace(/<[^>]+>/g, '').trim());
};
const interfaceOptions = p => p.element('dhcp-relay-interface').options.map(o => [o.value, o.selected]);
const modalVisible = p => p.element('dhcp-relay-modal').classList.contains('visible');
const alertText = p => p.element('output-modal-content').innerHTML;

test('table and delete dialog show the lists of named server groups', async () => {
    const p = await open(deviceReply({ dhcp_relay: [GROUPED_RELAY] }));
    assert.deepEqual(relayRow(p.element('content-area').innerHTML),
        ['MGMT', 'vlan101, vlan102, vlan104', '198.51.100.10, 198.51.100.11, 198.51.100.20', 'vlan4001_l3']);

    p.context.confirmDeleteDhcpRelay(0);
    assert.equal(p.element('delete-dhcp-relay-interface').textContent, 'vlan101, vlan102, vlan104');
});

test('Edit refuses an entry with named server groups and sends nothing', async () => {
    const p = await open(deviceReply({ dhcp_relay: [GROUPED_RELAY] }));
    p.context.editDhcpRelay(0);
    await settle();
    assert.equal(modalVisible(p), false);
    // get-device reads tor-01.yaml or tor-01.yml, so the text names neither as the file
    assert.match(alertText(p), /This DHCP relay cannot be edited here: it uses named server groups \(server_groups\)\. Edit the host_vars file of tor-01 \(inventory\/host_vars\/tor-01\.yaml or \.yml\) in the Fabric Editor instead; nothing was changed\./);
    assert.doesNotMatch(alertText(p), /Edit inventory\/host_vars\/tor-01\.yaml in/);
    assert.equal(p.element('output-modal-title').textContent, 'Warning');
    assert.deepEqual(p.posts(), []);
});

test('Edit refuses an entry whose giaddr pins an address', async () => {
    const p = await open(deviceReply({ dhcp_relay: [{ ...FLAT_RELAY, giaddr: { MGMT: { address: '192.0.2.31' } } }] }));
    p.context.editDhcpRelay(0);
    await settle();
    assert.equal(modalVisible(p), false);
    assert.match(alertText(p), /cannot be edited here: its gateway interface \(giaddr\) is a list or pins an address\./);
    assert.deepEqual(p.posts(), []);
});

test('an untouched Edit posts the stored values back and reports an update', async () => {
    const p = await open(deviceReply({ dhcp_relay: [FLAT_RELAY] }));
    p.context.editDhcpRelay(0);
    await settle();
    assert.equal(modalVisible(p), true);
    // vlan104 is not offered by the VLAN profiles of the device; it stays listed and selected
    assert.deepEqual(interfaceOptions(p), [['vlan101', true], ['vlan102', false], ['vlan104', true]]);
    assert.equal(p.element('dhcp-relay-servers').value, '198.51.100.10');
    assert.equal(p.element('dhcp-relay-upstream').value, 'vlan4001_l3, swp51');
    assert.equal(p.element('dhcp-relay-giaddr').value, 'MGMT');
    assert.equal(p.element('dhcp-relay-giaddr-toggle').checked, true);

    await p.context.saveDhcpRelay();
    assert.deepEqual(p.posts(), [{ action: 'save-dhcp-relay', hostname: null, body: {
        device: DEVICE, index: 0, vrf: 'MGMT', interfaces: ['vlan101', 'vlan104'], servers: ['198.51.100.10'],
        upstream: ['vlan4001_l3', 'swp51'], giaddr: 'MGMT',
    } }]);
    assert.match(alertText(p), /DHCP Relay updated successfully/);
    assert.equal(p.element('btn-save-dhcp-relay').textContent, 'Save Changes');
});

test('an empty stored upstream list is replaced by the derived one', async () => {
    const p = await open(deviceReply({ dhcp_relay: [{ ...FLAT_RELAY, upstream: [] }] }));
    p.context.editDhcpRelay(0);
    await settle();
    assert.equal(p.element('dhcp-relay-upstream').value, 'vlan4001_l3');
});

test('Create derives the upstream from the host-level vxlan_int', async () => {
    const p = await open(deviceReply());
    await p.context.openDhcpRelayModal();
    assert.equal(p.element('dhcp-relay-upstream').value, 'vlan4001_l3');
    assert.deepEqual(interfaceOptions(p), [['vlan101', false], ['vlan102', false]]);

    p.element('dhcp-relay-interface').options[0].selected = true;
    p.element('dhcp-relay-servers').value = '198.51.100.10';
    await p.context.saveDhcpRelay();
    assert.deepEqual(p.posts().map(c => c.body), [{
        device: DEVICE, index: null, vrf: 'MGMT', interfaces: ['vlan101'], servers: ['198.51.100.10'],
        upstream: ['vlan4001_l3'],
    }]);
    assert.match(alertText(p), /DHCP Relay created successfully/);
});

test('a device that has its VRFs and VLANs from a group is offered them', async () => {
    // "No tenant VRFs available", beside a table with these VRFs
    const p = await open(deviceReply({ vrfs: undefined, vlan_templates: undefined }));
    p.run('currentInherited = { vrfs: { names: ["default", "MGMT"] }, vlan_templates: { names: ["P_BMC_A", "P_BMC_B"] } }');
    // the button that opens the dialog was there only with VLANs of its own
    p.run('renderDeviceDashboard({ config: currentDeviceConfig, device_info: {}, vlan_profiles: vlanProfiles })');
    assert.match(p.element('content-area').innerHTML, /DHCP Relay \(0\)[\s\S]*?onclick="openDhcpRelayModal\(\)"/);
    p.run('currentInherited.vlan_templates = undefined; renderDeviceDashboard({ config: currentDeviceConfig, device_info: {}, vlan_profiles: vlanProfiles })');
    assert.doesNotMatch(p.element('content-area').innerHTML, /DHCP Relay/);
    p.run('currentInherited.vlan_templates = { names: ["P_BMC_A", "P_BMC_B"] }');
    await p.context.openDhcpRelayModal();
    assert.deepEqual(p.element('dhcp-relay-vrf').options.map(o => o.value), ['MGMT']);
    assert.deepEqual(interfaceOptions(p), [['vlan101', false], ['vlan102', false]]);
    // and what it has itself goes before that
    p.run('currentDeviceConfig.vrfs = { BLUE: {} }');
    await p.context.openDhcpRelayModal();
    assert.deepEqual(p.element('dhcp-relay-vrf').options.map(o => o.value), ['BLUE']);
});

test('upstream precedence: the host mapping, which replaces the group mapping, before the VRF key', async () => {
    const upstreamFor = async reply => {
        const p = await open(reply);
        await p.context.openDhcpRelayModal();
        return p.element('dhcp-relay-upstream').value;
    };
    // routing_configs.j2 renders evpn.vlan from the top-level vxlan_int mapping only, so
    // with the host mapping MGMT: 4001 in effect vlan4011_l3 would not exist on the switch
    assert.equal(await upstreamFor(deviceReply({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 4011 } } })), 'vlan4001_l3');
    assert.equal(await upstreamFor(deviceReply({ vxlan_int: undefined }, { vxlan_int_mapping: { MGMT: '3999' } })),
        'vlan3999_l3');
    assert.equal(await upstreamFor(deviceReply({ vxlan_int: { OTHER: 4000 } }, { vxlan_int_mapping: { MGMT: '3999' } })),
        '');
});

test('a relay without a derivable upstream is not sent', async () => {
    const p = await open(deviceReply({ vxlan_int: { OTHER: 4000 } }));
    await p.context.openDhcpRelayModal();
    p.element('dhcp-relay-interface').options[0].selected = true;
    p.element('dhcp-relay-servers').value = '198.51.100.10';
    await p.context.saveDhcpRelay();
    assert.deepEqual(p.posts(), []);
    assert.match(alertText(p), /No L3VNI VLAN \(vxlan_int\) is defined for VRF MGMT on this device, so the upstream interface cannot be derived\. Define vxlan_int for the VRF, or add the relay in the Fabric Editor\./);
    assert.equal(modalVisible(p), true);
});

test('a stored VRF the list does not offer stays selected, with its interfaces and upstream', async () => {
    const stored = { vrf: 'default', interfaces: ['vlan10'], servers: ['198.51.100.10'], upstream: ['swp51'] };
    const p = await open(deviceReply({ dhcp_relay: [stored] }));
    p.context.editDhcpRelay(0);
    await settle();
    const vrfSelect = p.element('dhcp-relay-vrf');
    assert.deepEqual(vrfSelect.options.map(o => o.value), ['MGMT', 'default']);
    assert.equal(vrfSelect.value, 'default');
    assert.deepEqual(interfaceOptions(p), [['vlan10', true]]);
    assert.equal(p.element('dhcp-relay-upstream').value, 'swp51');

    // another VRF: its own interfaces, nothing selected, derived upstream
    vrfSelect.value = 'MGMT';
    p.context.updateDhcpUpstream();
    assert.deepEqual(interfaceOptions(p), [['vlan101', false], ['vlan102', false]]);
    assert.equal(p.element('dhcp-relay-upstream').value, 'vlan4001_l3');

    // back to the stored VRF: the stored values return
    vrfSelect.value = 'default';
    p.context.updateDhcpUpstream();
    assert.deepEqual(interfaceOptions(p), [['vlan10', true]]);
    assert.equal(p.element('dhcp-relay-upstream').value, 'swp51');
});

test('a refused save keeps the dialog open and shows the server text escaped', async () => {
    const p = await open(deviceReply({ dhcp_relay: [FLAT_RELAY] }),
        { success: false, error: 'Invalid DHCP server IP: <b>x</b>' });
    p.context.editDhcpRelay(0);
    await settle();
    await p.context.saveDhcpRelay();
    assert.equal(modalVisible(p), true);
    assert.match(alertText(p), /Error: Invalid DHCP server IP: &lt;b&gt;x&lt;\/b&gt;/);
    assert.equal(p.element('btn-save-dhcp-relay').textContent, 'Save Changes');
});
