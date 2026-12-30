import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, device dashboard: the SVI address, bond mode and VXLAN
// interface columns show what the role renders for the host, a host with two
// host_vars files is flagged, and names or server text shown in a dialog are
// escaped.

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

const DEVICE = 'border-01';

function reply(config, overrides = {}) {
    return { success: true, config, device_info: { hostname: DEVICE, group: 'border', ip: '192.0.2.11' },
        port_profiles: {}, vlan_to_vrf: {}, vlan_profiles: {}, vxlan_int_mapping: {}, ...overrides };
}

// A page with the device loaded; every write action answers results[action] or success
async function open(deviceReply, results = {}) {
    const p = harness(call => {
        if (call.action === 'get-device') return deviceReply;
        if (call.action === 'get-all-leaked-subnets') return { success: true, leaked_subnets: {} };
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

// ---- SVI address ---------------------------------------------------------------

const PAIR = { vrr_enabled: true, even_ip: '192.0.2.2/29', odd_ip: '192.0.2.3/29', vrr_vip: '192.0.2.1/29' };
const NO_MATCH = 'no address matches this host - check mlag / evpn_mh / vrr_ip against ip / even_ip / odd_ip';

test('the SVI address follows the pair-side rule of the role, not the loopback parity', () => {
    const p = harness(() => ({ success: true }));
    const address = (config, vlan = PAIR) => p.context.resolveSviAddress(config, vlan);
    assert.deepEqual({ ...address({ lo_ip: '10.0.0.31/32', mlag: { priority: 1000 } }) }, { ip: '192.0.2.2/29', error: null });
    assert.deepEqual({ ...address({ lo_ip: '10.0.0.32/32', mlag: { priority: 2000 } }) }, { ip: '192.0.2.3/29', error: null });
    assert.deepEqual({ ...address({ vrr_ip: 'even', mlag: { priority: 2000 } }) }, { ip: '192.0.2.2/29', error: null });
    assert.deepEqual({ ...address({ evpn_mh: { df_preference: 40000 } }) }, { ip: '192.0.2.2/29', error: null });
    assert.deepEqual({ ...address({ evpn_mh: { df_preference: 10000 } }) }, { ip: '192.0.2.3/29', error: null });
    assert.deepEqual({ ...address({ vrr_ip: 'odd' }, { ...PAIR, vrr_enabled: false }) }, { ip: '192.0.2.3/29', error: null });
});

test('the SVI address reports what makes the render fail', () => {
    const p = harness(() => ({ success: true }));
    const address = (config, vlan = PAIR) => ({ ...p.context.resolveSviAddress(config, vlan) });
    assert.deepEqual(address({ mlag: { priority: 32768 } }), { ip: null,
        error: 'mlag.priority 32768 is neither 1000 (even_ip) nor 2000 (odd_ip); set vrr_ip: even|odd' });
    assert.deepEqual(address({ evpn_mh: { df_preference: 50000 } }), { ip: null,
        error: 'evpn_mh.df_preference 50000 is neither 40000 (even_ip) nor 10000 (odd_ip); set vrr_ip: even|odd' });
    assert.deepEqual(address({ vrr_ip: 'left' }), { ip: null, error: "vrr_ip is 'left', expected 'even' or 'odd'" });
    assert.deepEqual(address({ lo_ip: '10.0.0.1/32' }, { ip: '198.51.100.1/24' }), { ip: '198.51.100.1/24', error: null });
    assert.deepEqual(address({ lo_ip: '10.0.0.1/32' }), { ip: null, error: NO_MATCH });
    assert.deepEqual(address({ mlag: {} }, { ip: '198.51.100.1/24' }), { ip: null, error: NO_MATCH });
    assert.deepEqual(address({ mlag: { priority: 1000 } }, { ip: null, vrr_vip: null, even_ip: null, odd_ip: null }),
        { ip: null, error: null });
});

const EXIT_PROFILE = { vlan_id: '2000', vlan_count: 1, vrr_enabled: true, vrr_vip: '192.0.2.1/29',
    even_ip: '192.0.2.2/29', odd_ip: '192.0.2.3/29', ip: null, vrf: 'EXIT' };

test('the SVI table shows the address of the even side on an odd-numbered loopback', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.31/32', mlag: { priority: 1000 }, vlan_templates: ['VLAN_EXIT'] },
        { vlan_profiles: { VLAN_EXIT: EXIT_PROFILE } }));
    const row = rows(content(p), 'SVI / Gateway IPs')[0];
    assert.equal(text(row[2]), '192.0.2.1/29');
    assert.equal(text(row[3]), '192.0.2.2/29');
    assert.doesNotMatch(row.join(''), /192\.0\.2\.3\/29/);
});

test('the management address comes from the inventory when host_vars has none', async () => {
    const shown = p => text(content(p).split('Management IP</div>')[1].split('</div>')[0]);
    assert.equal(shown(await open(reply({ lo_ip: '10.0.0.31/32' }))), '192.0.2.11');
    assert.equal(shown(await open(reply({ mgmt_ip: '192.0.2.99/24' }))), '192.0.2.99/24');
});

test('the SVI table marks an address the role cannot resolve', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.31/32', mlag: { priority: 32768 }, vlan_templates: ['VLAN_EXIT'] },
        { vlan_profiles: { VLAN_EXIT: EXIT_PROFILE } }));
    const row = rows(content(p), 'SVI / Gateway IPs')[0];
    assert.equal(row[3], '<span class="badge badge-red" title="Generate fails for this device: mlag.priority 32768 ' +
        'is neither 1000 (even_ip) nor 2000 (odd_ip); set vrr_ip: even|odd">unresolved</span>');
    assert.equal(text(row[4]), 'EXIT');
    assert.doesNotMatch(row.join(''), /L2 Only/);
});

test('a VLAN without IPv4 keys is still L2 Only', async () => {
    const p = await open(reply({ mlag: { priority: 1000 }, vlan_templates: ['VLAN_L2'] },
        { vlan_profiles: { VLAN_L2: { vlan_id: '300', vlan_count: 1, vrr_enabled: false, vrf: 'default' } } }));
    const row = rows(content(p), 'SVI / Gateway IPs')[0];
    assert.equal(row[3], '-');
    assert.equal(text(row[4]), 'L2 Only');
});

// ---- IPv6 ----------------------------------------------------------------------

const PAIR6 = { ipv6: true, even_ip6: '2001:db8:109::2/64', odd_ip6: '2001:db8:109::3/64', vrr_vip6: '2001:db8:109::1/64' };
const NO_MATCH6 = 'no IPv6 address matches this host - check mlag / evpn_mh / vrr_ip against ip6 / even_ip6 / odd_ip6';

test('the IPv6 SVI address follows the same rule as the IPv4 one', () => {
    const p = harness(() => ({ success: true }));
    const address6 = (config, vlan = PAIR6) => ({ ...p.context.resolveSviAddress(config, vlan, '6') });
    assert.deepEqual(address6({ vrr_ip: 'even' }), { ip: '2001:db8:109::2/64', error: null });
    assert.deepEqual(address6({ evpn_mh: { df_preference: 10000 } }), { ip: '2001:db8:109::3/64', error: null });
    assert.deepEqual(address6({ lo_ip: '10.0.0.1/32' }, { ipv6: true, ip6: '2001:db8:10::1/64' }), { ip: '2001:db8:10::1/64', error: null });
    assert.deepEqual(address6({ mlag: { priority: 32768 } }), { ip: null,
        error: 'mlag.priority 32768 is neither 1000 (even_ip) nor 2000 (odd_ip); set vrr_ip: even|odd' });
    assert.deepEqual(address6({ lo_ip: '10.0.0.1/32' }), { ip: null, error: NO_MATCH6 });
    // the template renders IPv6 only with ipv6: true, and then requires an address
    assert.deepEqual(address6({ vrr_ip: 'even' }, { ...PAIR6, ipv6: false }), { ip: null, error: null });
    assert.deepEqual(address6({ vrr_ip: 'even' }, { ipv6: true, ...PAIR }), { ip: null, error: NO_MATCH6 });
    assert.deepEqual(address6({ vrr_ip: 'even' }, { ipv6: true }), { ip: null, error: null });
});

const INBAND6 = { vlan_id: '111', vlan_count: 1, vrr_enabled: true, vrr_vip: null, even_ip: null, odd_ip: null, ip: null,
    vrf: 'TENANT6', vlans: { 111: { vrf: 'TENANT6', ...PAIR6 } } };

test('an SVI with only IPv6 addresses shows them and its VRF, not L2 Only', async () => {
    const p = await open(reply({ vrr_ip: 'even', vlan_templates: ['VLAN_INBAND6'] }, { vlan_profiles: { VLAN_INBAND6: INBAND6 } }));
    const row = rows(content(p), 'SVI / Gateway IPs')[0];
    assert.equal(text(row[2]), '2001:db8:109::1/64');
    assert.equal(text(row[3]), '2001:db8:109::2/64');
    assert.equal(text(row[4]), 'TENANT6');
    assert.doesNotMatch(row.join(''), /L2 Only|2001:db8:109::3/);
});

test('a dual-stack SVI shows both addresses, the first VLAN of a range decides', async () => {
    const profile = { ...EXIT_PROFILE, vlan_id: '2000-2001', vlan_count: 2,
        vlans: { 2001: { ipv6: true, ip6: '2001:db8:ffff::1/64' }, 2000: { vrf: 'EXIT', ...PAIR, ...PAIR6 } } };
    const p = await open(reply({ mlag: { priority: 2000 }, vlan_templates: ['VLAN_EXIT'] }, { vlan_profiles: { VLAN_EXIT: profile } }));
    const row = rows(content(p), 'SVI / Gateway IPs')[0];
    assert.equal(text(row[2]), '192.0.2.1/29 2001:db8:109::1/64');
    assert.equal(text(row[3]), '192.0.2.3/29 2001:db8:109::3/64');
    assert.equal(text(row[4]), 'EXIT');
});

test('an IPv6 address the role cannot resolve is marked, the row is not L2 Only', async () => {
    const p = await open(reply({ mlag: { priority: 32768 }, vlan_templates: ['VLAN_INBAND6'] }, { vlan_profiles: { VLAN_INBAND6: INBAND6 } }));
    const row = rows(content(p), 'SVI / Gateway IPs')[0];
    assert.equal(row[3], '<span class="badge badge-red" title="Generate fails for this device: mlag.priority 32768 ' +
        'is neither 1000 (even_ip) nor 2000 (odd_ip); set vrr_ip: even|odd">unresolved</span>');
    assert.equal(text(row[4]), 'TENANT6');
});

test('a routed port shows its IPv6 address in the IP column', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32', interfaces: {
        swp10: { description: 'to_host_a', ipv6: '2001:db8:10:1::1/64', vrf: 'TENANT6' },
        swp11: { ip: '192.0.2.9/31', ipv6: '2001:db8:10:2::1/64' },
        swp12: { ip: '192.0.2.11/31' },
        swp13: { description: 'unused' },
    } }));
    const ip = rows(content(p), '<th>Interface</th>').map(r => text(r[2]));
    assert.deepEqual(ip, ['2001:db8:10:1::1/64', '192.0.2.9/31 2001:db8:10:2::1/64', '192.0.2.11/31', '-']);
});

// ---- bonds, VRF table, host_vars warning ----------------------------------------

test('the bonds table shows the mode the role renders', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32', bonds: {
        b1: { bond_members: ['swp1'] },
        b2: { bond_members: ['swp2'], mode: 'static' },
        b3: { bond_members: ['swp3'], bond_mode: 'static' },
        b4: { bond_members: ['swp4'], bond_mode: 'active' },
    } }));
    const html = content(p);
    assert.match(html, /<th>Bond Mode<\/th>/);
    assert.doesNotMatch(html, /LACP Mode|PASSIVE|ACTIVE/);
    const mode = rows(html, 'Bonds / LAG').map(r => r[7]);
    assert.deepEqual(mode.map(text), ['LACP', 'STATIC', 'LACP', 'LACP']);
    assert.equal(mode[0], '<span class="badge badge-green" title="">LACP</span>');
    assert.equal(mode[1], '<span class="badge badge-blue" title="">STATIC</span>');
    assert.equal(mode[2], '<span class="badge badge-green" title="host_vars has bond_mode: static, which the role ' +
        'does not read; it renders mode: lacp">LACP</span>');
});

test('the VRF table shows the VXLAN interface of the mapping in effect', async () => {
    const p = await open(reply({ lo_ip: '10.0.0.1/32', vrfs: { MGMT: { l3vni: 60000 } } },
        { vxlan_int_mapping: { MGMT: '4001' } }));
    assert.equal(text(rows(content(p), 'VRF Name')[0][1]), 'vlan4001_l3');
});

test('a host with two host_vars files gets a warning above the dashboard', async () => {
    const warning = 'W <b>';
    const banner = /^<div class="host-vars-warning"[^>]*><strong>Warning:<\/strong> W &lt;b&gt;<\/div>/;
    let p = await open(reply({ lo_ip: '10.0.0.1/32' }, { host_vars_warning: warning }));
    assert.match(content(p), banner);
    assert.match(content(p), /Overview/);

    // also when the file NFA reads is empty
    p = await open(reply({}, { host_vars_warning: warning }));
    assert.match(content(p), banner);
    assert.match(content(p), /No Configuration/);

    // groups that disagree have their own warning
    p = await open(reply({ lo_ip: '10.0.0.1/32' }, { host_vars_warning: null, inherited_warning: warning }));
    assert.match(content(p), banner);
    assert.match(content(p), /Overview/);

    p = await open(reply({ lo_ip: '10.0.0.1/32' }, { host_vars_warning: null }));
    assert.doesNotMatch(content(p), /host-vars-warning/);
    p = await open(reply({}));
    assert.doesNotMatch(content(p), /host-vars-warning/);
});

// ---- names and server text in dialogs --------------------------------------------

const NAME = '<img src=x onerror=alert(1)>';
const ESC = '&lt;img src=x onerror=alert(1)&gt;';
const BASE = reply({ lo_ip: '10.0.0.1/32' });

test('the delete confirmation and its result escape the interface name', async () => {
    let p = await open(BASE);
    p.element('interface-edit-name').value = NAME;
    p.element('interface-edit-type').value = 'bond';
    p.context.confirmDeleteInterface();
    const question = p.element('confirm-modal-message').innerHTML;
    assert.ok(question.includes('<strong>' + ESC + '</strong>'), question);
    assert.doesNotMatch(question, /<img/);

    await p.context.executeDeleteInterface(NAME, 'bond');
    assert.ok(output(p).includes(ESC + ' deleted successfully'), output(p));
    assert.doesNotMatch(output(p), /<img/);
    // the request still carries the name as stored
    assert.deepEqual(p.posts().map(c => [c.action, c.body]), [['delete-bond', { device: DEVICE, name: NAME }]]);

    p = await open(BASE, { 'delete-bond': { success: false, error: 'Bond ' + NAME + ' not found' } });
    await p.context.executeDeleteInterface(NAME, 'bond');
    assert.ok(output(p).includes('Error: Bond ' + ESC + ' not found'), output(p));
    assert.doesNotMatch(output(p), /<img/);
});

test('removing a VLAN profile from the device escapes its name and the server text', async () => {
    let p = await open(BASE);
    await p.context.unassignVlan(NAME);
    assert.ok(output(p).includes('"' + ESC + '" removed from ' + DEVICE), output(p));
    assert.doesNotMatch(output(p), /<img/);
    assert.deepEqual(p.posts()[0].body, { device: DEVICE, vlan: NAME });

    const error = 'VLAN ' + NAME + ' not found in device config (may be inherited from group_vars)';
    p = await open(BASE, { 'unassign-vlan': { success: false, error } });
    await p.context.unassignVlan(NAME);
    assert.ok(output(p).includes('Error: VLAN ' + ESC + ' not found in device config'), output(p));
    assert.doesNotMatch(output(p), /<img/);
});

test('assigning VLAN profiles escapes their names', async () => {
    const p = await open(BASE);
    const boxes = [NAME, 'VLAN_A'].map(value => ({ value }));
    p.context.document.querySelectorAll = selector => (selector === 'input[name="assign-vlan"]:checked' ? boxes : []);
    await p.context.assignVlans();
    assert.ok(output(p).includes('Assigned: ' + ESC + ', VLAN_A'), output(p));
    assert.doesNotMatch(output(p), /<img/);
    assert.deepEqual(p.posts()[0].body, { device: DEVICE, vlans: [NAME, 'VLAN_A'] });
});

test('deleting a VLAN profile escapes its name and the port profile name', async () => {
    const p = await open(BASE, { 'delete-vlan': { success: true, port_profile: NAME, port_profile_deleted: true } });
    p.element('delete-confirm-modal').dataset.profileName = NAME;
    await p.context.deleteVlan();
    assert.ok(output(p).includes('VLAN profile "' + ESC + '" deleted successfully!'), output(p));
    assert.ok(output(p).includes('Port profile also removed: ' + ESC), output(p));
    assert.doesNotMatch(output(p), /<img/);
    assert.deepEqual(p.posts()[0].body, { profile_name: NAME });
});

// ---- What a device has from its groups -----------------------------------------

const FROM = (names, file, overrides = {}) => ({ names, text: '', file: 'group_vars/' + file, sure: true, ...overrides });
const section = (html, title) => text(html.split('<div class="dashboard-section">').find(part => part.includes(title)) || '');

test('VLANs, ports and bonds of a group are shown with their file', async () => {
    const inherited = { vlan_templates: FROM(['VLAN_A', NAME], 'dc1/vlans.yaml'), interfaces: FROM(['swp1', 'swp2'], 'dc1/ports.yaml'),
        bonds: FROM(['bond1'], 'leafs.yml', { sure: false }), vrfs: FROM(['RED', 'BLUE'], 'dc1/vrfs.yaml'), dhcp_relay: FROM(['RED'], 'dc1/vrfs.yaml') };
    const p = await open(reply({ vrr_ip: 'even' }), { 'get-inherited': { success: true, inherited } });
    assert.doesNotMatch(content(p), /No VLANs assigned to this device|<img/);
    assert.match(section(content(p), 'VLAN Profiles ('), /VLAN Profiles \(2\).*VLAN_A.*From group_vars\/dc1\/vlans\.yaml, like the other devices of that group\. Change it there, in the Fabric Editor\./);
    assert.match(section(content(p), 'Interfaces ('), /^Interfaces \(2\) swp1swp2 From group_vars\/dc1\/ports\.yaml/);
    assert.match(section(content(p), 'Bonds / LAG ('), /^Bonds \/ LAG \(1\) bond1 Perhaps from group_vars\/leafs\.yml/);
    // "VRFs (0) No VRFs assigned to this device" stood above the VLANs that are in them
    assert.match(section(content(p), 'VRFs ('), /^VRFs \(2\).*REDBLUE From group_vars\/dc1\/vrfs\.yaml, like the other devices of that group\./);
    assert.match(section(content(p), 'DHCP Relay ('), /^DHCP Relay \(1\).*RED From group_vars\/dc1\/vrfs\.yaml/);
    // Edit lists them too: a change of a profile reaches the devices of the group
    p.context.openEditVlanModal();
    assert.match(p.element('edit-vlan-list').innerHTML, /data-vlan="VLAN_A" onclick="editVlan/);
    // Without a file of its own the device has nothing else to show
    const bare = await open(reply({}), { 'get-inherited': { success: true, inherited } });
    assert.match(text(content(bare)), /does not have a host_vars configuration file.*VRFs \(2\).*VLAN Profiles \(2\).*DHCP Relay \(1\).*Interfaces \(2\).*Bonds \/ LAG \(1\)/);
});

test('a long list, an expression and no answer', async () => {
    const many = Array.from({ length: 100 }, (_, i) => 'V' + i);
    let p = await open(reply({ vrr_ip: 'even' }), { 'get-inherited': { success: true, inherited: { vlan_templates: FROM(many, 'all/vlans.yaml'),
        vrfs: FROM([], 'all/vrfs.yaml', { text: '{{ vrfs_of_hall_3 }}' }), bonds: FROM([], 'all/bonds.yaml', { text: '{{ <b> }}' }) } } });
    assert.match(section(content(p), 'VRFs ('), /^VRFs \(\?\).*\{\{ vrfs_of_hall_3 \}\} From group_vars\/all\/vrfs\.yaml/);
    assert.match(section(content(p), 'VLAN Profiles ('), /\(100\).*V79and 20 more/);
    assert.match(content(p), /Bonds \/ LAG \(\?\)[\s\S]*<code>\{\{ &lt;b&gt; \}\}<\/code>/);
    for (const answer of [{ success: false, error: 'x' }, null]) {
        p = await open(reply({ vrr_ip: 'even' }), { 'get-inherited': answer });
        assert.match(content(p), /VLAN Profiles \(0\)[\s\S]*No VLANs assigned to this device/);
    }
});
