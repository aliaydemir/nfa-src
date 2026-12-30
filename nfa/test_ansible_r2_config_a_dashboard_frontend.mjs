import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, device page:
// - the L3VNI VLAN shown for a VRF, and the DHCP relay upstream derived from
//   it, is the one the role renders (the top-level vxlan_int mapping in effect);
//   where the group-level mappings differ on a VRF, nothing is concluded from them;
// - the VRF column of the Interfaces and Bonds tables is the VRF of the SVI
//   this host renders for the VLAN of the port, or the vrf key of a routed one;
// - Git Reset resets the host_vars file get-device read, parsed or not;
// - inventory names in dialog lists and option lists are shown as text and
//   never become part of an inline handler.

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
            const call = { action: query.get('action'), hostname: query.get('hostname'), file: query.get('file'),
                base: query.get('base'), method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : null };
            calls.push(call);
            const data = await handler(call);
            return { ok: true, status: 200, json: async () => data };
        },
    });
    vm.runInContext(script, context);
    return { context, element, calls, run: code => vm.runInContext(code, context),
        posts: () => calls.filter(c => c.body !== null) };
}

const DEVICE = 'leaf-a1';

function reply(config, overrides = {}) {
    return { success: true, config, device_info: { hostname: DEVICE, group: 'leaf', ip: '192.0.2.11' },
        port_profiles: {}, vlan_to_vrf: {}, vlan_profiles: {}, vxlan_int_mapping: {}, ...overrides };
}

// A page with the device loaded; get-device answers deviceReply (or deviceReply(hostname)),
// every other action results[action] or success
async function open(deviceReply, results = {}) {
    const p = harness(call => {
        if (call.action === 'get-device') return typeof deviceReply === 'function' ? deviceReply(call.hostname) : deviceReply;
        if (call.action === 'get-all-leaked-subnets' && !results[call.action]) return { success: true, leaked_subnets: {} };
        return results[call.action] || { success: true };
    });
    await p.context.selectDevice(DEVICE);
    return p;
}

const content = p => p.element('content-area').innerHTML;
const output = p => p.element('output-modal-content').innerHTML;
// Rows of the first table after a section title, as arrays of cell markup
const rows = (html, title) => {
    const section = html.slice(html.indexOf(title));
    const body = section.slice(section.indexOf('<tbody>'), section.indexOf('</tbody>'));
    return [...body.matchAll(/<tr>([\s\S]*?)<\/tr>/g)].map(r => [...r[1].matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map(c => c[1].trim()));
};
const text = markup => markup.replace(/<[^>]+>/g, '').replace(/\s+/g, ' ').trim();

// ---- L3VNI VLAN of a VRF -----------------------------------------------------------

const SVI_PROFILES = { P_BMC_A: { vlan_id: '101', vlan_count: 1, vrf: 'MGMT', vlans: { 101: { vrf: 'MGMT' } } } };
// get-device reply of a host with VRF MGMT; vxlan_int_mapping is what get-device
// reports as in effect: the host mapping when the host has one, else the group one
const relayHost = (config, mapping) => reply({ lo_ip: '10.0.0.31/32', vlan_templates: ['P_BMC_A'], ...config },
    { vlan_profiles: SVI_PROFILES, vxlan_int_mapping: mapping });
const KEY_ONLY_GROUP = relayHost({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 3209 } } }, { RED: '4999' });
const KEY_ONLY_HOST = relayHost({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 3209 } }, vxlan_int: { RED: 4999 } }, { RED: '4999' });

test('the L3VNI VLAN of a VRF is the one of the vxlan_int mapping in effect', () => {
    const p = harness(() => ({ success: true }));
    const vlan = (config, mapping, vrf = 'MGMT') => p.context.renderedL3vniVlan(config, mapping, vrf);
    const keyed = { vrfs: { MGMT: { l3vni: 60000, vxlan_int: 4011 } } };
    // a host mapping replaces the group mapping as a whole
    assert.equal(vlan({ ...keyed, vxlan_int: { MGMT: 4001 } }, { MGMT: '3999' }), 4001);
    assert.equal(vlan({ ...keyed, vxlan_int: { OTHER: 4000 } }, { MGMT: '3999' }), null);
    assert.equal(vlan({ ...keyed, vxlan_int: null }, { MGMT: '3999' }), null);
    assert.equal(vlan({ ...keyed, vxlan_int: {} }, {}), null);
    // the group mapping, when the host has none
    assert.equal(vlan(keyed, { MGMT: '3999' }), '3999');
    assert.equal(vlan(keyed, { RED: '4999' }), null);
    // the key inside the VRF entry counts only where no mapping is in effect
    assert.equal(vlan(keyed, {}), 4011);
    assert.equal(vlan(keyed, undefined), 4011);
    assert.equal(vlan({ vrfs: { MGMT: { l3vni: 60000 } } }, {}), null);
    assert.equal(vlan(null, { MGMT: '3999' }), '3999');
});

test('a VRF whose VLAN depends on which group mapping applies keeps the VLAN of its vrfs entry', () => {
    const p = harness(() => ({ success: true }));
    const vlan = (config, mapping, unsure) => p.context.renderedL3vniVlan(config, mapping, 'MGMT', unsure);
    const keyed = { vrfs: { MGMT: { l3vni: 60000, vxlan_int: 4011 } } };
    // the group mappings differ on the VRF: nothing is concluded from them
    assert.equal(vlan(keyed, {}, ['MGMT']), 4011);
    assert.equal(vlan(keyed, { RED: '4999' }, ['MGMT', 'BLUE']), 4011);
    assert.equal(vlan({ vrfs: { MGMT: { l3vni: 60000 } } }, {}, ['MGMT']), null);
    // they differ on other VRFs only: every one of them lacks this VRF
    assert.equal(vlan(keyed, {}, ['RED']), null);
    assert.equal(vlan(keyed, { MGMT: '3999' }, ['RED']), '3999');
    // a host mapping replaces them all
    assert.equal(vlan({ ...keyed, vxlan_int: { MGMT: 4001 } }, {}, ['MGMT']), 4001);
    assert.equal(vlan({ ...keyed, vxlan_int: { OTHER: 4000 } }, {}, ['MGMT']), null);
});

test('the VRF table and the relay upstream do not show a VLAN the role does not render', async () => {
    const shown = async deviceReply => {
        const p = await open(deviceReply);
        await p.context.openDhcpRelayModal();
        return [text(rows(content(p), 'VRF Name')[0][1]), p.element('dhcp-relay-upstream').value];
    };
    // a mapping is in effect and has no entry for the VRF: its vrfs.<vrf>.vxlan_int is not rendered
    assert.deepEqual(await shown(KEY_ONLY_GROUP), ['-', '']);
    assert.deepEqual(await shown(KEY_ONLY_HOST), ['-', '']);
    assert.doesNotMatch(content(await open(KEY_ONLY_GROUP)), /vlan3209_l3/);
    // the mapping wins over the key
    assert.deepEqual(await shown(relayHost({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 4011 } }, vxlan_int: { MGMT: 4001 } },
        { MGMT: '4001' })), ['vlan4001_l3', 'vlan4001_l3']);
    // an inventory without any mapping keeps using the key
    assert.deepEqual(await shown(relayHost({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 4011 } } }, {})),
        ['vlan4011_l3', 'vlan4011_l3']);
});

// get-device replies of an inventory whose group_vars carry more than one
// vxlan_int mapping: vxlan_int_mapping holds what all of them agree on,
// vxlan_int_unsure the VRFs they differ on
const UNSURE_KEYED = relayHost({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 3209 } } }, { BLUE: '4002' });
UNSURE_KEYED.vxlan_int_unsure = ['MGMT', 'RED'];
const UNSURE_BARE = relayHost({ vrfs: { MGMT: { l3vni: 60000 } } }, { BLUE: '4002' });
UNSURE_BARE.vxlan_int_unsure = ['MGMT'];
const UNSURE_OTHERS = relayHost({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 3209 } } }, {});
UNSURE_OTHERS.vxlan_int_unsure = ['RED'];

test('group mappings that differ on a VRF neither hide nor replace the VLAN of its vrfs entry', async () => {
    const shown = async deviceReply => {
        const p = await open(deviceReply);
        await p.context.openDhcpRelayModal();
        return [text(rows(content(p), 'VRF Name')[0][1]), p.element('dhcp-relay-upstream').value];
    };
    assert.deepEqual(await shown(UNSURE_KEYED), ['vlan3209_l3', 'vlan3209_l3']);
    assert.deepEqual(await shown(UNSURE_BARE), ['-', '']);
    // no group mapping has the VRF, whichever applies: its key is not rendered
    assert.deepEqual(await shown(UNSURE_OTHERS), ['-', '']);
});

async function saveRelay(deviceReply) {
    const p = await open(deviceReply);
    await p.context.openDhcpRelayModal();
    p.element('dhcp-relay-interface').options[0].selected = true;
    p.element('dhcp-relay-servers').value = '198.51.100.10';
    await p.context.saveDhcpRelay();
    return p;
}
const REFUSED = 'VRF MGMT has vxlan_int 3209 only inside its vrfs entry, which the role does not render, so vlan3209_l3 ' +
    'does not exist on this device and the upstream interface cannot be derived. ';

test('a relay for a VRF whose VLAN is only in its vrfs entry is refused and says where the VLAN belongs', async () => {
    let p = await saveRelay(KEY_ONLY_HOST);
    assert.deepEqual(p.posts(), []);
    assert.equal(text(decode(output(p))), REFUSED + 'Add "MGMT: 3209" to the top-level vxlan_int mapping in the host_vars ' +
        'of this device (Fabric Editor), then save the relay again.');
    assert.equal(p.element('dhcp-relay-modal').classList.contains('visible'), true);

    // without a mapping of its own the device follows the group mapping; a new
    // host mapping with this entry alone would drop the VLANs of its other VRFs
    p = await saveRelay(KEY_ONLY_GROUP);
    assert.deepEqual(p.posts(), []);
    assert.equal(text(decode(output(p))), REFUSED + 'This device uses the group-level vxlan_int mapping, which has no entry ' +
        'for the VRF. In the Fabric Editor, add "MGMT: 3209" to that mapping, or give the device a top-level vxlan_int ' +
        'mapping of its own in host_vars that lists every VRF of the device (it replaces the group-level mapping as a whole). ' +
        'Then save the relay again.');
});

test('a relay for a VRF without any L3VNI VLAN keeps its own refusal, and a derivable one is sent', async () => {
    let p = await saveRelay(relayHost({ vrfs: { MGMT: { l3vni: 60000 } } }, { RED: '4999' }));
    assert.deepEqual(p.posts(), []);
    assert.equal(text(decode(output(p))), 'No L3VNI VLAN (vxlan_int) is defined for VRF MGMT on this device, so the upstream ' +
        'interface cannot be derived. Define vxlan_int for the VRF, or add the relay in the Fabric Editor.');

    p = await saveRelay(relayHost({ vrfs: { MGMT: { l3vni: 60000, vxlan_int: 3209 } }, vxlan_int: { MGMT: 3209 } }, { MGMT: '3209' }));
    assert.deepEqual(p.posts().map(c => c.body), [{ device: DEVICE, index: null, vrf: 'MGMT', interfaces: ['vlan101'],
        servers: ['198.51.100.10'], upstream: ['vlan3209_l3'] }]);
});

test('a relay for a VRF the group mappings differ on is sent with the VLAN of its vrfs entry', async () => {
    const p = await saveRelay(UNSURE_KEYED);
    assert.deepEqual(p.posts().map(c => c.body), [{ device: DEVICE, index: null, vrf: 'MGMT', interfaces: ['vlan101'],
        servers: ['198.51.100.10'], upstream: ['vlan3209_l3'] }]);
});

test('without that entry the refusal says that the VLAN is not known, not that it does not exist', async () => {
    let p = await saveRelay(UNSURE_BARE);
    assert.deepEqual(p.posts(), []);
    assert.equal(text(decode(output(p))), 'Cannot tell which L3VNI VLAN VRF MGMT has on this device: the vxlan_int mappings in ' +
        'group_vars differ or apply to some groups only, so the upstream interface cannot be derived. Give the device a ' +
        'top-level vxlan_int mapping of its own in host_vars that lists every VRF of the device (it replaces the group-level ' +
        'mapping as a whole), or add the relay in the Fabric Editor.');
    assert.equal(p.element('dhcp-relay-modal').classList.contains('visible'), true);

    // a VRF that none of the differing mappings has keeps the refusal of a key that is not rendered
    p = await saveRelay(UNSURE_OTHERS);
    assert.deepEqual(p.posts(), []);
    assert.ok(text(decode(output(p))).startsWith(REFUSED + 'This device uses the group-level vxlan_int mapping'), output(p));

    // a mapping of the device itself is conclusive again
    const own = relayHost({ vrfs: { MGMT: { l3vni: 60000 } }, vxlan_int: { RED: 4999 } }, { RED: '4999' });
    own.vxlan_int_unsure = ['MGMT'];
    p = await saveRelay(own);
    assert.deepEqual(p.posts(), []);
    assert.ok(text(decode(output(p))).startsWith('No L3VNI VLAN (vxlan_int) is defined for VRF MGMT on this device'), output(p));
});

test('the refusal shows the VRF name and the stored value as text', async () => {
    const name = '<img src=x onerror=alert(1)>';
    const p = await saveRelay(reply({ lo_ip: '10.0.0.31/32', vlan_templates: ['P_X'], vrfs: { [name]: { vxlan_int: '<b>7</b>' } } },
        { vlan_profiles: { P_X: { vlan_id: '101', vlan_count: 1, vrf: name, vlans: { 101: { vrf: name } } } },
            vxlan_int_mapping: { RED: '4999' } }));
    assert.deepEqual(p.posts(), []);
    assert.doesNotMatch(output(p), /<img|<b>/);
    assert.ok(output(p).includes('VRF &lt;img src=x onerror=alert(1)&gt; has vxlan_int &lt;b&gt;7&lt;/b&gt; only'), output(p));
});

// ---- VRF column of the Interfaces and Bonds tables -----------------------------------

// vlan_profiles.yaml as get-device returns it: VLANs 100 and 101 sit in profiles
// this host does not attach, with a VRF it does not have; VLAN 300 is L2-only;
// VLAN 400 has an SVI and no vrf key.
const PROFILES = {
    VLAN_INBAND_100: { vlan_id: '100', vrf: 'vrf-prov', vlans: { 100: { vrf: 'vrf-prov', even_ip: '192.0.2.2/24', odd_ip: '192.0.2.3/24' } } },
    VLAN_INBAND_101: { vlan_id: '101', vrf: 'vrf-prov', vlans: { 101: { vrf: 'vrf-prov', ip: '192.0.2.129/25' } } },
    VLAN_TENANT_200: { vlan_id: '200', vrf: 'RED', vlans: { 200: { vrf: 'RED', vrr_vip: '198.51.100.1/24' } } },
    VLAN_L2_300: { vlan_id: '300', vrf: 'default', vlans: { 300: { l2vni: 100300 } } },
    VLAN_GLOBAL_400: { vlan_id: '400', vrf: 'default', vlans: { 400: { ip: '203.0.113.1/24' } } },
};
const access = vlan => ({ sw_port_mode: 'access', access_vlan: vlan });
const FLEET = { vlan_profiles: PROFILES,
    port_profiles: { ACCESS_VLAN_100: access(100), ACCESS_VLAN_200: access(200), ACCESS_VLAN_300: access(300),
        ACCESS_VLAN_400: access(400), ACCESS_VLAN_500: access(500) },
    vlan_to_vrf: { 100: 'vrf-prov', 101: 'vrf-prov', 200: 'RED' } };
const PORT_HOST = {
    vrfs: { default: {}, infra: {}, RED: {} },
    vlan_templates: ['VLAN_TENANT_200', 'VLAN_L2_300', 'VLAN_GLOBAL_400'],
    vlan_unique: { cpu_inband: { vlans: { 100: { ip: '192.0.2.249/24', vrf: 'infra' } } } },
    bonds: { bond1: { bond_members: ['swp3'], sw_port_profile: 'ACCESS_VLAN_100' },
        bond2: { bond_members: ['swp4'], sw_port_profile: 'ACCESS_VLAN_300' },
        bond3: { bond_members: ['swp10'], sw_port_profile: 'ACCESS_VLAN_400' },
        bond4: { bond_members: ['swp11'] } },
    interfaces: {
        swp1: { sw_port_profile: 'ACCESS_VLAN_100' }, swp2: { sw_port_profile: 'ACCESS_VLAN_200' },
        swp3: {}, swp4: {}, swp5: { sw_port_profile: 'ACCESS_VLAN_300' }, swp6: { sw_port_profile: 'ACCESS_VLAN_400' },
        swp7: { sw_port_profile: 'ACCESS_VLAN_500' }, swp8: { ip: '10.0.0.1/31' }, swp9: { ip: '10.0.0.3/31', vrf: 'RED' },
        swp25: { subinterfaces: { 100: { vlan: 101, ip: '10.88.0.9/30' }, 200: { vlan: 100, ip: '10.88.0.13/30', vrf: 'RED' } } },
    },
};
const vrfOf = (table, name, column) => text(table.find(row => text(row[0]) === name)[column]);

test('the VRF of a bridged port is the VRF of the SVI this host renders for its VLAN', async () => {
    const p = await open(reply(PORT_HOST, FLEET));
    const table = rows(content(p), 'Interfaces (');
    assert.equal(vrfOf(table, 'swp1', 6), 'infra');     // vlan_unique of the host, not the vrf-prov of a profile it does not attach
    assert.equal(vrfOf(table, 'swp3', 6), 'infra');     // a bond member follows the profile of its bond
    assert.equal(vrfOf(table, 'swp2', 6), 'RED');       // attached profile
    assert.equal(vrfOf(table, 'swp6', 6), 'default');   // SVI without a vrf key
    assert.equal(vrfOf(table, 'swp5', 6), '-');         // L2-only VLAN on this host
    assert.equal(vrfOf(table, 'swp7', 6), '-');         // VLAN the host does not define
    assert.doesNotMatch(content(p), /vrf-prov/);
});

test('a routed port and a sub-interface show their own vrf key only', async () => {
    const p = await open(reply(PORT_HOST, FLEET));
    const table = rows(content(p), 'Interfaces (');
    assert.equal(vrfOf(table, 'swp8', 6), 'default');
    assert.equal(vrfOf(table, 'swp9', 6), 'RED');
    assert.equal(vrfOf(table, 'swp25.100', 6), 'default');   // dot1q tag 101 is not bridge VLAN 101
    assert.equal(vrfOf(table, 'swp25.200', 6), 'RED');
    // without a default VRF on the host an unkeyed routed port shows none
    const bare = await open(reply({ ...PORT_HOST, vrfs: { RED: {} } }, FLEET));
    assert.equal(vrfOf(rows(content(bare), 'Interfaces ('), 'swp8', 6), '-');
});

test('the bonds table resolves the VRF the same way', async () => {
    const p = await open(reply(PORT_HOST, FLEET));
    const table = rows(content(p), 'Bonds / LAG (');
    assert.equal(vrfOf(table, 'bond1', 5), 'infra');
    assert.equal(vrfOf(table, 'bond2', 5), '-');
    assert.equal(vrfOf(table, 'bond3', 5), 'default');
    assert.equal(vrfOf(table, 'bond4', 5), '-');
});

test('a vlan_unique SVI needs ip or ip6; a profile SVI any of its address keys', async () => {
    const host = { vrfs: { default: {}, A: {}, B: {} },
        vlan_templates: ['P6', 'PNULL'],
        vlan_unique: { g: { vlans: { 500: { vrr_vip: '192.0.2.1/24', vrf: 'A' }, 600: { ip6: '2001:db8::1/64', vrf: 'B' } } } },
        interfaces: { swp1: { sw_port_profile: 'ACCESS_VLAN_500' }, swp2: { sw_port_profile: 'ACCESS_VLAN_600' },
            swp3: { sw_port_profile: 'ACCESS_VLAN_700' }, swp4: { sw_port_profile: 'ACCESS_VLAN_800' } } };
    const fleet = { port_profiles: { ACCESS_VLAN_500: access(500), ACCESS_VLAN_600: access(600), ACCESS_VLAN_700: access(700),
        ACCESS_VLAN_800: access(800) },
        vlan_profiles: { P6: { vlan_id: '700', vlans: { 700: { vrf: 'A', odd_ip6: '2001:db8:7::3/64' } } },
            // a key that is present with no value still makes the role render the SVI
            PNULL: { vlan_id: '800', vlans: { 800: { vrf: 'B', ip: null } } } } };
    const table = rows(content(await open(reply(host, fleet))), 'Interfaces (');
    assert.deepEqual(['swp1', 'swp2', 'swp3', 'swp4'].map(name => vrfOf(table, name, 6)), ['-', 'B', 'A', 'B']);
});

// A trunk bridges no single VLAN unless it has a native one; a routed bond
// carries its own vrf key. GONE is a port profile that does not exist.
const TRUNK_FLEET = { ...FLEET, port_profiles: { ...FLEET.port_profiles,
    TRUNK_ALL: { sw_port_mode: 'trunk', trunk_allowed_vlan_all: true },
    TRUNK_NATIVE_200: { sw_port_mode: 'trunk', trunk_allowed_vlan_all: true, native_vlan: 200 } } };
const TRUNK_HOST = {
    vrfs: { default: {}, RED: {} },
    vlan_templates: ['VLAN_TENANT_200'],
    bonds: { bond_trunk: { bond_members: ['swp2'], sw_port_profile: 'TRUNK_ALL' },
        bond_l3: { bond_members: ['swp4'], ip: '10.9.9.1/31', vrf: 'RED' } },
    interfaces: { swp1: { sw_port_profile: 'TRUNK_ALL' }, swp2: {}, swp3: { sw_port_profile: 'TRUNK_NATIVE_200' }, swp4: {},
        swp5: { sw_port_profile: 'GONE' } },
};

test('a trunk without a native VLAN is in no VRF, in both tables', async () => {
    const p = await open(reply(TRUNK_HOST, TRUNK_FLEET));
    const ports = rows(content(p), 'Interfaces (');
    assert.equal(vrfOf(ports, 'swp1', 6), '-');
    assert.equal(vrfOf(ports, 'swp2', 6), '-');         // member of the trunk bond
    assert.equal(vrfOf(rows(content(p), 'Bonds / LAG ('), 'bond_trunk', 5), '-');
    assert.equal(vrfOf(ports, 'swp3', 6), 'RED');       // the SVI of its native VLAN
    // the role does not bridge a port whose profile does not exist
    assert.equal(vrfOf(ports, 'swp5', 6), 'default');
});

test('a routed bond and its members show the vrf key of the bond', async () => {
    const p = await open(reply(TRUNK_HOST, TRUNK_FLEET));
    assert.equal(vrfOf(rows(content(p), 'Bonds / LAG ('), 'bond_l3', 5), 'RED');
    assert.equal(vrfOf(rows(content(p), 'Interfaces ('), 'swp4', 6), 'RED');
});

// ---- Git Reset -----------------------------------------------------------------------

async function gitReset(p) {
    await p.context.confirmGitReset();
    const question = p.element('confirm-modal-message').innerHTML;
    p.context.executeConfirm();
    await settle();
    return { question, requests: p.calls.filter(c => c.action === 'git-reset-file').map(c => [c.method, c.base, c.file]) };
}

test('Git Reset names and resets the host_vars file get-device read', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32' }, { host_vars_file: DEVICE + '.yml' }),
        { 'git-reset-file': { success: true, output: 'File reset to last commit.' } });
    const { question, requests } = await gitReset(p);
    assert.match(question, /reset <strong>leaf-a1\.yml<\/strong> to the last commit\?/);
    assert.deepEqual(requests, [['POST', 'ansible', 'inventory/host_vars/leaf-a1.yml']]);
    assert.equal(p.element('output-modal-title').textContent, 'Success');
    assert.match(output(p), /✓ leaf-a1\.yml has been reset to last commit/);
    assert.doesNotMatch(question + output(p), /leaf-a1\.yaml/);
    // the device is read again after the reset
    assert.equal(p.calls.filter(c => c.action === 'get-device').length, 2);
});

test('Git Reset falls back to <host>.yaml when get-device named no file', async () => {
    for (const named of [{ host_vars_file: DEVICE + '.yaml' }, { host_vars_file: null }, {}]) {
        const p = await open(reply({ lo_ip: '10.0.0.1/32' }, named));
        const { question, requests } = await gitReset(p);
        assert.match(question, /reset <strong>leaf-a1\.yaml<\/strong> to the last commit\?/);
        assert.deepEqual(requests, [['POST', 'ansible', 'inventory/host_vars/leaf-a1.yaml']]);
    }
});

test('the file name belongs to the selected device', async () => {
    const replies = { [DEVICE]: reply({ lo_ip: '10.0.0.1/32' }, { host_vars_file: DEVICE + '.yml' }) };
    const p = await open(hostname => replies[hostname] || { success: false, error: 'could not parse host_vars' });
    // a reload of the same device that fails keeps the name it had
    delete replies[DEVICE];
    await p.context.selectDevice(DEVICE);
    assert.deepEqual((await gitReset(p)).requests, [['POST', 'ansible', 'inventory/host_vars/leaf-a1.yml']]);
    // another device does not inherit it
    await p.context.selectDevice('leaf-b2');
    assert.deepEqual((await gitReset(p)).requests.slice(1), [['POST', 'ansible', 'inventory/host_vars/leaf-b2.yaml']]);
});

test('Git Reset names the file of a device whose host_vars could not be parsed', async () => {
    const broken = { success: false, error: 'while parsing a flow sequence', host_vars_file: DEVICE + '.yml' };
    const p = await open(broken, { 'git-reset-file': { success: true, output: 'File reset to last commit.' } });
    const { question, requests } = await gitReset(p);
    assert.match(question, /reset <strong>leaf-a1\.yml<\/strong> to the last commit\?/);
    assert.deepEqual(requests, [['POST', 'ansible', 'inventory/host_vars/leaf-a1.yml']]);

    // a failure reply that names no file (the host has none) clears the name of an earlier load
    const replies = [reply({ lo_ip: '10.0.0.1/32' }, { host_vars_file: DEVICE + '.yml' }),
        { success: false, error: 'vlan_profiles.yaml: mapping values are not allowed here', host_vars_file: null }];
    const again = await open(() => replies.shift());
    await again.context.selectDevice(DEVICE);
    assert.deepEqual((await gitReset(again)).requests, [['POST', 'ansible', 'inventory/host_vars/leaf-a1.yaml']]);
});

test('a refused Git Reset shows the reason of the backend', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32' }), { 'git-reset-file': { success: false, error: 'File not found' } });
    await gitReset(p);
    assert.equal(p.element('output-modal-title').textContent, 'Error');
    assert.equal(text(output(p)), 'File not found');
});

// ---- names in dialog lists and option lists --------------------------------------------

// A name that closes the attribute and the tag when it is put into markup as is
const BREAK = '"><img src=x onerror=alert(1)>';
const BREAK_ESC = '&quot;&gt;&lt;img src=x onerror=alert(1)&gt;';

function functionSource(name) {
    const match = script.match(new RegExp('function ' + name + '\\('));
    assert.ok(match, 'function not found: ' + name);
    let depth = 0, end = script.indexOf('{', script.indexOf(')', match.index));
    for (; end < script.length; end++) {
        if (script[end] === '{') depth++;
        else if (script[end] === '}' && --depth === 0) break;
    }
    return script.slice(match.index, end + 1);
}

test('the list and option builders interpolate no unescaped name', () => {
    const builders = ['openVlanModal', 'openEditVlanModal', 'loadVlanLeakingTargets', 'openEditVrfModal', 'populateVrfDropdown',
        'populateBondDropdown', 'populateVlanProfilesDropdown', 'openDhcpRelayModal', 'updateDhcpUpstream',
        'editVlan', 'loadEditVlanLeakingTargets', 'openVrfModal', 'toggleLeakingOptions', 'openCreateSubifModal'];
    for (const name of builders) {
        const unescaped = functionSource(name).split('\n').map(line => line.trim()).filter(line =>
            /<option value="\$\{(?!escapeHtml\()/.test(line) || /\son[a-z]+="[^"]*\$\{/.test(line));
        assert.deepEqual(unescaped, [], name);
    }
    // No option list anywhere in the page takes a value as it is
    assert.deepEqual(script.split('\n').map(line => line.trim()).filter(line =>
        /<option value="\$\{(?!escapeHtml\()/.test(line)), []);
    // The same for the text and the route-map of an option built from a
    // value: every interpolation is escaped (modeLabel is a fixed word)
    const options = [...script.matchAll(/<option value="\$\{[^`\n]*<\/option>/g)].map(m => m[0]);
    assert.ok(options.length >= 15, String(options.length));
    for (const option of options) {
        const text = option.slice(option.lastIndexOf('>', option.length - '</option>'.length - 1) + 1);
        assert.deepEqual([...text.matchAll(/\$\{(?!escapeHtml\(|modeLabel\})[^}]*\}/g)].map(m => m[0]), [], option);
        assert.doesNotMatch(option, /data-routemap="\$\{(?!escapeHtml\()/);
    }
});

// What a click on the button of a list entry runs: the handler text with `this`
// bound to the element, whose dataset the browser fills from the data-* attributes
function click(p, markup, title) {
    const tag = markup.match(new RegExp('<button[^>]*title="' + title + '"[^>]*>'))[0];
    const dataset = Object.fromEntries([...tag.matchAll(/data-([a-z]+)="([^"]*)"/g)].map(m => [m[1], decode(m[2])]));
    p.context.clicked = { dataset };
    vm.runInContext(`(function () { ${decode(tag.match(/onclick="([^"]*)"/)[1])} }).call(clicked)`, p.context);
}

test('the Edit VLANs and Edit VRFs lists hand names over in data attributes', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32', vlan_templates: [BREAK], vrfs: { default: {}, [BREAK]: {} } }));
    const received = [];
    for (const name of ['editVlan', 'confirmDeleteVlan', 'confirmUnassignVrf']) p.context[name] = value => received.push([name, value]);

    p.context.openEditVlanModal();
    const vlans = p.element('edit-vlan-list').innerHTML;
    assert.doesNotMatch(vlans, /<img/);
    assert.ok(vlans.includes(`data-vlan="${BREAK_ESC}" onclick="editVlan(this.dataset.vlan)"`), vlans);
    assert.ok(vlans.includes(`data-vlan="${BREAK_ESC}" onclick="closeEditVlanModal(); confirmDeleteVlan(this.dataset.vlan)"`), vlans);
    click(p, vlans, 'Edit');
    click(p, vlans, 'Delete');

    await p.context.openEditVrfModal();
    const vrfs = p.element('edit-vrf-list').innerHTML;
    assert.doesNotMatch(vrfs, /<img/);
    assert.ok(vrfs.includes(`data-vrf="${BREAK_ESC}" onclick="closeEditVrfModal(); confirmUnassignVrf(this.dataset.vrf)"`), vrfs);
    click(p, vrfs, 'Remove from device');

    // the handlers get the name as it is stored
    assert.deepEqual(received, [['editVlan', BREAK], ['confirmDeleteVlan', BREAK], ['confirmUnassignVrf', BREAK]]);
});

test('option lists escape inventory names and keep them as the option value', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32', vlan_templates: ['P_X'], vrfs: { default: {}, [BREAK]: {} }, bonds: { [BREAK]: {} } },
        { port_profiles: { [BREAK]: { sw_port_mode: 'access' } },
            vlan_profiles: { P_X: { vlan_id: '7', vlan_count: 1, vrf: BREAK, vlans: { [BREAK]: { vrf: BREAK } } } } }),
    { 'get-vrfs': { success: true, vrfs: ['default', BREAK], undefined_vrfs: [] },
        'get-leaking-targets': { success: true, leaking_map: { [BREAK]: [{ target_vrf: BREAK, route_map: BREAK }] } } });
    const offers = (id, value = BREAK) => {
        const select = p.element(id);
        assert.doesNotMatch(select.innerHTML, /<img/, id);
        assert.ok(select.options.some(o => o.value === value), id + ': ' + select.innerHTML);
    };
    p.context.openVlanModal();
    await settle();
    offers('vlan-vrf');
    p.element('vlan-vrf').value = BREAK;
    await p.context.loadVlanLeakingTargets();
    offers('vlan-leak-target-vrf');
    assert.ok(p.element('vlan-leak-target-vrf').innerHTML.includes(`data-routemap="${BREAK_ESC}"`));
    p.context.populateVrfDropdown('interface-edit-vrf', '');
    offers('interface-edit-vrf');
    p.context.populateBondDropdown('interface-edit-bond-select', '');
    offers('interface-edit-bond-select');
    p.context.populateVlanProfilesDropdown('interface-edit-profile', '');
    offers('interface-edit-profile');
    await p.context.openDhcpRelayModal();
    offers('dhcp-relay-vrf');
    p.element('dhcp-relay-vrf').value = BREAK;
    p.context.updateDhcpUpstream();
    offers('dhcp-relay-interface', 'vlan' + BREAK);
});

test('the interface list of the relay dialog is escaped before a VRF is chosen', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32', vlan_templates: ['P_X'], vrfs: { default: {} } },
        { vlan_profiles: { P_X: { vlan_id: '7', vlan_count: 1, vrf: 'default', vlans: { [BREAK]: {} } } } }));
    let markup = '';
    const select = p.element('dhcp-relay-interface');
    Object.defineProperty(select, 'innerHTML', { get: () => markup, set: value => { markup += String(value); } });
    await p.context.openDhcpRelayModal();
    assert.ok(markup.includes(`<option value="vlan${BREAK_ESC}">vlan${BREAK_ESC}</option>`), markup);
    assert.doesNotMatch(markup, /<img/);
});

// ---- Leak To column of the VLAN table -------------------------------------------------

test('Leak To shows every VRF that imports through the route-map of the leak', async () => {
    const profiles = { P_X: { vlan_id: '101', vlan_count: 1, vrf: 'RED', ip: '198.51.100.1/24',
        vlans: { 101: { vrf: 'RED', ip: '198.51.100.1/24' } } } };
    const config = { lo_ip: '10.0.0.31/32', vlan_templates: ['P_X'], vrfs: { RED: {}, BLUE: {}, [BREAK]: {} } };
    const leaked = entry => ({ 'get-all-leaked-subnets': { success: true, leaked_subnets: { '198.51.100.0/24': entry } } });

    let p = await open(reply(config, { vlan_profiles: profiles }),
        leaked({ target_vrf: 'BLUE', target_vrfs: ['BLUE', BREAK], route_map: 'IMPORT_X' }));
    const badges = [...content(p).matchAll(/<span class="badge [^"]*">([^<]*)<\/span>/g)].map(m => m[1]);
    assert.ok(badges.includes('BLUE') && badges.includes(BREAK_ESC), badges.join(' | '));
    assert.doesNotMatch(content(p), /<img/);

    // The answer of a server that names one target only
    p = await open(reply(config, { vlan_profiles: profiles }), leaked({ target_vrf: 'BLUE', route_map: 'IMPORT_X' }));
    assert.ok([...content(p).matchAll(/<span class="badge [^"]*">([^<]*)<\/span>/g)].some(m => m[1] === 'BLUE'));

    // Another device leaks it, and this one has no entry in its own prefix-list
    for (const [devices, here] of [[['other'], true], [['other', p.run('selectedDevice')], false]]) {
        p = await open(reply(config, { vlan_profiles: profiles }), leaked({ target_vrf: 'BLUE', route_map: 'IMPORT_X', not_on: devices }));
        assert.equal([...content(p).matchAll(/<span class="badge [^"]*">([^<]*)<\/span>/g)].some(m => m[1] === 'BLUE'), here);
        assert.equal(content(p).includes('title="Other devices leak this subnet to BLUE. The prefix-list IMPORT_X of this one has no entry for it.">not on this device</span>'), !here);
    }

    // A device without the VRF leaks nothing to it, whatever the others do
    for (const not_on of [undefined, [p.run('selectedDevice')]]) {
        p = await open(reply({ ...config, vrfs: { RED: {} } }, { vlan_profiles: profiles }), leaked({ target_vrf: 'BLUE', route_map: 'IMPORT_X', not_on }));
        assert.doesNotMatch(content(p), />BLUE<|not on this device/);
    }
});

test('Leak To names only the VRFs that import from the VRF of the VLAN', async () => {
    const profiles = { P_X: { vlan_id: '101', vlan_count: 1, vrf: 'RED', ip: '198.51.100.1/24',
        vlans: { 101: { vrf: 'RED', ip: '198.51.100.1/24' } } } };
    const config = { lo_ip: '10.0.0.31/32', vlan_templates: ['P_X'], vrfs: { RED: {}, BLUE: {}, GREEN: {} } };
    const names = p => [...content(p).matchAll(/<span class="badge [^"]*">([^<]*)<\/span>/g)].map(m => m[1]);
    const leaked = sources => ({ 'get-all-leaked-subnets': { success: true, leaked_subnets: { '198.51.100.0/24': {
        target_vrf: 'GREEN', target_vrfs: ['BLUE', 'GREEN'], route_map: 'IMPORT_X', target_sources: sources } } } });

    // GREEN imports from another VRF through a route-map of the same name
    let p = await open(reply(config, { vlan_profiles: profiles }), leaked({ BLUE: ['RED'], GREEN: ['OTHER'] }));
    assert.ok(names(p).includes('BLUE') && !names(p).includes('GREEN'), names(p).join(' | '));

    // Nobody imports from RED through it: the entry leaks nothing for this VLAN
    p = await open(reply(config, { vlan_profiles: profiles }), leaked({ BLUE: ['OTHER'], GREEN: ['OTHER'] }));
    assert.ok(!names(p).includes('BLUE') && !names(p).includes('GREEN'), names(p).join(' | '));
});
