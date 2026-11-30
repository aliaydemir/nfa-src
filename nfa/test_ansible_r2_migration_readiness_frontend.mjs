// Fabric Migration, Step 2 readiness: a target VLAN is defined on a device
// when the role would render it there, from a vlan_profiles entry named in the
// host's vlan_templates or from the host's own vlan_unique, and a DHCP relay is
// found in the flat form, in named server_groups and in dhcp_relay6. The
// target info of a mapping names the VRF the affected devices put the VLAN in.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-migration.html', import.meta.url), 'utf8');
function fragment(start, end) {
    const from = source.indexOf(start);
    assert.notEqual(from, -1, 'not found: ' + start);
    const to = source.indexOf(end, from);
    assert.notEqual(to, -1, 'not found: ' + end);
    return source.slice(from, to);
}

// Runs the real Step 2 code (profileInfo, targetInfoHtml, renderReadiness) on canned get-device data.
function page({devices, rows = [], mappings = {}}) {
    const elements = {};
    const $ = id => elements[id] || (elements[id] = {textContent: '', innerHTML: '', value: ''});
    const context = vm.createContext({console, $, escapeHtml: v => String(v == null ? '' : v),
        document: {querySelectorAll: () => []}, canEnter: () => true, distinctProfiles: () => new Map()});
    vm.runInContext(`let deviceData = ${JSON.stringify(devices)}, portProfiles = ${JSON.stringify(PORT_PROFILES)},
        vlanProfilesData = ${JSON.stringify(VLAN_PROFILES)}, portRows = ${JSON.stringify(rows)}, mappings = ${JSON.stringify(mappings)};`
        + fragment('    // ---------- Step 2: mapping', '    // ---------- Step 3: preview & apply')
        + '; globalThis.api = {renderReadiness, targetInfoHtml, deviceVlanSource, relayInterfaces, setMapping};', context);
    const text = html => html.replace(/<br>/g, '\n').replace(/<[^>]+>/g, '').replace(/&middot;/g, '·').replace(/&#10003;/g, 'v');
    return {
        api: context.api,
        readiness() {
            context.api.renderReadiness();
            const html = $('readiness-box').innerHTML;
            return {warn: /note-box warn/.test(html), text: text(html), lines: text(html).split('\n').filter(l => /\(vlan \d+\)/.test(l))};
        },
        target: name => text(context.api.targetInfoHtml(name)),
        // the map-info cell of one source row, as setMapping() left it
        cell: src => text($('mapinfo-' + src).innerHTML),
    };
}
const plain = value => JSON.parse(JSON.stringify(value));
const PORT_PROFILES = {
    ACC_10: {sw_port_mode: 'access', access_vlan: 10}, ACC_20: {sw_port_mode: 'access', access_vlan: 20},
    ACC_40: {sw_port_mode: 'access', access_vlan: 40}, TRUNK: {sw_port_mode: 'trunk'}};
// vlan_profiles of get-device: group_vars profiles only, VLAN 40 is in none of them
const VLAN_PROFILES = {
    TOR_10: {vrf: 'mgmt-a', vlans: {10: {vrf: 'mgmt-a', vrr_vip: '192.0.2.1/26'}}},
    TOR_20: {vrf: 'mgmt-a', vlans: {20: {vrf: 'mgmt-a', vrr_vip: '192.0.2.65/26'}}},
    LEAF_L2_20: {vrf: 'default', vlans: {20: {l2vni: 100020}}},
    EDGE_20: {vrf: 'edge', vlans: {20: {vrf: 'edge', vrr_vip: '192.0.2.129/26'}}},
};
const TOR = {config: {vlan_templates: ['TOR_10', 'TOR_20'],
    vlan_unique: {stretched: {vlans: {40: {ip: '192.0.2.130/26', vrf: 'mgmt-a'}}}},
    dhcp_relay: [{vrf: 'mgmt-a', server_groups: {bmc: {interfaces: ['vlan10', 'vlan20'], servers: ['198.51.100.1']},
                                                 console: {interfaces: ['vlan40'], servers: ['198.51.100.2']}}}]}};
const LEAF = {config: {vlan_templates: ['LEAF_L2_20'], dhcp_relay: [{vrf: 'mgmt-a', interfaces: ['vlan20'], servers: ['198.51.100.1']}]}};
const row = (device, name, profile) => ({device, section: 'interfaces', name, profile, checked: true});

test('a VLAN the host defines in vlan_unique is ready, its relay is found in server_groups and its VRF is shown', () => {
    const p = page({devices: {tor: TOR}, rows: [row('tor', 'swp1', 'ACC_20'), row('tor', 'swp2', 'ACC_10')],
                    mappings: {ACC_20: 'ACC_40', ACC_10: 'ACC_20'}});
    const r = p.readiness();
    assert.equal(r.warn, false);
    assert.match(r.text, /^Readiness check \(target VLAN \+ DHCP relay on each affected device\):\n/);
    assert.deepEqual(r.lines, [
        'tor · ACC_40 (vlan 40): VLAN OK (vlan_unique: stretched) · relay OK',
        'tor · ACC_20 (vlan 20): VLAN OK (vlan_templates: TOR_20) · relay OK']);
    assert.equal(p.target('ACC_40'), 'v vlan 40 · mgmt-a');
    // A VLAN of a group_vars profile keeps the text it had
    assert.equal(p.target('ACC_20'), 'v vlan 20 · mgmt-a · gw 192.0.2.65/26');
});

test('the profile the device itself lists counts, not the first profile that carries the VLAN', () => {
    const p = page({devices: {leaf: LEAF}, rows: [row('leaf', 'swp1', 'ACC_10')], mappings: {ACC_10: 'ACC_20'}});
    const r = p.readiness();
    assert.equal(r.warn, false);
    // The flat relay form (interfaces at relay level) is still found
    assert.deepEqual(r.lines, ['leaf · ACC_20 (vlan 20): VLAN OK (vlan_templates: LEAF_L2_20) · relay OK']);
});

test('a VLAN the device defines nowhere is still reported, and its VRF is not called default', () => {
    const p = page({devices: {leaf: LEAF}, rows: [row('leaf', 'swp1', 'ACC_20'), row('leaf', 'swp2', 'ACC_10')],
                    mappings: {ACC_20: 'ACC_40', ACC_10: 'ACC_40'}});
    const r = p.readiness();
    assert.equal(r.warn, true);
    assert.deepEqual(r.lines, ['leaf · ACC_40 (vlan 40): VLAN NOT DEFINED (vlan 40 is in no vlan_templates profile ' +
        'and no vlan_unique group of this device) · relay not found (may be intentional)']);
    assert.match(r.text, /A target VLAN that is not defined on a switch is not provisioned there\. Fix in Fabric Config before deploying\.$/);
    assert.equal(p.target('ACC_40'), 'vlan 40 · VRF not known (VLAN 40 is in no vlan_profiles entry)');
});

test('a profile that is only named like the listed one does not count', () => {
    // The role looks the listed name up as it is; TOR_20 is not LEAF_L2_20 or TOR_20_L2
    const other = {config: {vlan_templates: ['TOR_20_L2', 'TOR_10']}};
    const p = page({devices: {other}, rows: [row('other', 'swp1', 'ACC_10')], mappings: {ACC_10: 'ACC_20'}});
    const r = p.readiness();
    assert.equal(r.warn, true);
    assert.match(r.lines[0], /^other · ACC_20 \(vlan 20\): VLAN NOT DEFINED /);
});

test('devices that disagree about the VRF of a host-defined VLAN are not given one VRF', () => {
    const second = {config: {vlan_unique: {local: {vlans: {40: {ip: '192.0.2.194/26', vrf: 'mgmt-b'}}}}}};
    const rows = [row('tor', 'swp1', 'ACC_20'), row('second', 'swp1', 'ACC_20')];
    const p = page({devices: {tor: TOR, second}, rows, mappings: {ACC_20: 'ACC_40'}});
    assert.equal(p.readiness().warn, false);
    assert.equal(p.target('ACC_40'), 'vlan 40 · VRF differs per device (mgmt-a, mgmt-b)');
    // A device that does not define the VLAN at all still leaves the VRF unknown
    const undefinedToo = page({devices: {tor: TOR, second, leaf: LEAF}, rows: [...rows, row('leaf', 'swp1', 'ACC_20')],
                               mappings: {ACC_20: 'ACC_40'}});
    assert.equal(undefinedToo.target('ACC_40'), 'vlan 40 · VRF not known (VLAN 40 is in no vlan_profiles entry)');
    // One device alone names it
    const one = page({devices: {tor: TOR, second}, rows: rows.slice(1), mappings: {ACC_20: 'ACC_40'}});
    assert.equal(one.target('ACC_40'), 'v vlan 40 · mgmt-b');
});

// VLAN 20 is in the group_vars profile TOR_20 (vrf mgmt-a); these devices take it from somewhere else
const OWN_VRF = {config: {vlan_unique: {tenant: {vlans: {20: {ip6: '2001:db8:20::1/64', vrf: 'tenant-b'}}}},
                          dhcp_relay6: [{vrf: 'tenant-b', interfaces: ['vlan20'], upstream: ['vlan4001_l3']}]}};
const OTHER_PROFILE = {config: {vlan_templates: ['EDGE_20']}};

test('the target info names the VRF the device itself puts the VLAN in, not that of the first profile', () => {
    const p = page({devices: {own: OWN_VRF}, rows: [row('own', 'swp1', 'ACC_10')], mappings: {ACC_10: 'ACC_20'}});
    // Not 'mgmt-a · gw 192.0.2.65/26': that is TOR_20, which this device does not use
    assert.equal(p.target('ACC_20'), 'v vlan 20 · tenant-b');
    assert.deepEqual(p.readiness().lines, ['own · ACC_20 (vlan 20): VLAN OK (vlan_unique: tenant) · relay OK (dhcp_relay6)']);
    // A profile of the device's own vlan_templates that is not the first one carrying the VLAN
    const other = page({devices: {other: OTHER_PROFILE}, rows: [row('other', 'swp1', 'ACC_10')], mappings: {ACC_10: 'ACC_20'}});
    assert.equal(other.target('ACC_20'), 'v vlan 20 · edge');
    // An SVI without a vrf key is in the default VRF
    const plainSvi = {config: {vlan_unique: {local: {vlans: {20: {ip: '192.0.2.70/26'}}}}}};
    const inDefault = page({devices: {plainSvi}, rows: [row('plainSvi', 'swp1', 'ACC_10')], mappings: {ACC_10: 'ACC_20'}});
    assert.equal(inDefault.target('ACC_20'), 'v vlan 20 · default');
});

test('a device that uses the first profile, only bridges the VLAN or does not define it keeps the profile text', () => {
    const PROFILE = 'v vlan 20 · mgmt-a · gw 192.0.2.65/26';
    const undefinedHere = {config: {vlan_templates: ['TOR_10']}};
    for (const [name, device] of [['tor', TOR], ['leaf', LEAF], ['undefinedHere', undefinedHere]]) {
        const p = page({devices: {[name]: device}, rows: [row(name, 'swp1', 'ACC_10')], mappings: {ACC_10: 'ACC_20'}});
        assert.equal(p.target('ACC_20'), PROFILE, name);
    }
    // All of them together agree with the profile
    const all = page({devices: {tor: TOR, leaf: LEAF, undefinedHere},
                      rows: ['tor', 'leaf', 'undefinedHere'].map(d => row(d, 'swp1', 'ACC_10')), mappings: {ACC_10: 'ACC_20'}});
    assert.equal(all.target('ACC_20'), PROFILE);
    // No affected device (the target is not mapped): the profile text
    assert.equal(page({devices: {own: OWN_VRF}, rows: [row('own', 'swp1', 'ACC_10')]}).target('ACC_20'), PROFILE);
});

test('devices that put a profile VLAN in different VRFs are named as such, without a gateway', () => {
    const rows = [row('tor', 'swp1', 'ACC_10'), row('own', 'swp1', 'ACC_10')];
    const p = page({devices: {tor: TOR, own: OWN_VRF}, rows, mappings: {ACC_10: 'ACC_20'}});
    assert.equal(p.target('ACC_20'), 'vlan 20 · VRF differs per device (mgmt-a, tenant-b)');
    // Rows that are not selected or mapped to another target do not count
    rows[1].checked = false;
    const one = page({devices: {tor: TOR, own: OWN_VRF}, rows, mappings: {ACC_10: 'ACC_20'}});
    assert.equal(one.target('ACC_20'), 'v vlan 20 · mgmt-a · gw 192.0.2.65/26');
    // The same VRF from a device's own entry and from the profile: one VRF, but not the profile's gateway
    const same = {config: {vlan_unique: {local: {vlans: {20: {ip: '192.0.2.70/26', vrf: 'mgmt-a'}}}}}};
    const agree = page({devices: {tor: TOR, same}, rows: [row('tor', 'swp1', 'ACC_10'), row('same', 'swp1', 'ACC_10')],
                        mappings: {ACC_10: 'ACC_20'}});
    assert.equal(agree.target('ACC_20'), 'v vlan 20 · mgmt-a');
});

test('an IPv6 relay of dhcp_relay6 counts as a relay, read from its flat interfaces list', () => {
    const lines = device => page({devices: {device}, rows: [row('device', 'swp1', 'ACC_10')], mappings: {ACC_10: 'ACC_20'}})
        .readiness().lines.map(l => l.split(' · ').pop());
    const base = {vlan_templates: ['TOR_20']};
    assert.deepEqual(lines({config: {...base, dhcp_relay6: [{vrf: 'mgmt-a', interfaces: ['vlan10']},
                                                             {vrf: 'mgmt-a', interfaces: ['vlan20']}]}}), ['relay OK (dhcp_relay6)']);
    // With an IPv4 relay the line keeps its text
    assert.deepEqual(lines({config: {...base, dhcp_relay: [{vrf: 'mgmt-a', interfaces: ['vlan20']}],
                                     dhcp_relay6: [{vrf: 'mgmt-a', interfaces: ['vlan20']}]}}), ['relay OK']);
    // dhcp_relay.j2 reads no server_groups of a dhcp_relay6 entry, and another VLAN is not this one
    for (const relay6 of [[{vrf: 'mgmt-a', server_groups: {a: {interfaces: ['vlan20']}}}], [{vrf: 'mgmt-a', interfaces: ['vlan200']}],
                          [{vrf: 'mgmt-a', upstream: ['vlan20']}], [null, 'vlan20', {interfaces: 'vlan20'}], {interfaces: ['vlan20']}, 'vlan20']) {
        assert.deepEqual(lines({config: {...base, dhcp_relay6: relay6}}), ['relay not found (may be intentional)'], JSON.stringify(relay6));
    }
});

test('every row mapped to one target shows the same info after each change of a mapping', () => {
    // tor defines VLAN 40 itself, leaf does not define it
    const p = page({devices: {tor: TOR, leaf: LEAF}, rows: [row('tor', 'swp1', 'ACC_10'), row('leaf', 'swp1', 'ACC_20')]});
    const UNKNOWN = 'vlan 40 · VRF not known (VLAN 40 is in no vlan_profiles entry)';
    p.api.setMapping('ACC_10', 'ACC_40');
    assert.deepEqual([p.cell('ACC_10'), p.cell('ACC_20')], ['v vlan 40 · mgmt-a', '']);
    p.api.setMapping('ACC_20', 'ACC_40');
    assert.deepEqual([p.cell('ACC_10'), p.cell('ACC_20')], [UNKNOWN, UNKNOWN]);
    assert.equal(p.cell('ACC_10'), p.target('ACC_40'));
    // Taking the second mapping away brings the first row back to its own devices
    p.api.setMapping('ACC_20', '');
    assert.deepEqual([p.cell('ACC_10'), p.cell('ACC_20')], ['v vlan 40 · mgmt-a', '']);
    // A row mapped to another target is left as it is
    p.api.setMapping('ACC_20', 'TRUNK');
    assert.deepEqual([p.cell('ACC_10'), p.cell('ACC_20')], ['v vlan 40 · mgmt-a', 'mode trunk']);
});

test('a target without an access VLAN has no readiness line', () => {
    const p = page({devices: {tor: TOR}, rows: [row('tor', 'swp1', 'ACC_20')], mappings: {ACC_20: 'TRUNK'}});
    assert.deepEqual(p.readiness(), {warn: false, text: '', lines: []});
    assert.equal(p.target('TRUNK'), 'mode trunk');
});

test('the VLAN source and the relay interfaces tolerate unusual host_vars', () => {
    const odd = {config: {vlan_templates: 'TOR_10', vlan_unique: {empty: null, list: {vlans: ['40']}, bare: {vlans: {40: null}}},
                          dhcp_relay: {interfaces: ['vlan40']}}};
    const {api, readiness} = page({devices: {odd, none: {}}, rows: [row('odd', 'swp1', 'ACC_20')], mappings: {ACC_20: 'ACC_40'}});
    assert.deepEqual(plain(api.deviceVlanSource('odd', 40)), {from: 'vlan_unique', name: 'bare', vrf: 'default'});
    assert.equal(api.deviceVlanSource('odd', 10), null);
    assert.equal(api.deviceVlanSource('none', 10), null);
    assert.equal(api.deviceVlanSource('missing', 10), null);
    assert.deepEqual(plain(api.relayInterfaces({server_groups: {}, interfaces: ['vlan10']})), ['vlan10']);
    assert.deepEqual(plain(api.relayInterfaces({server_groups: {a: null, b: {interfaces: 'vlan10'}, c: {interfaces: ['vlan20']}},
                                                interfaces: ['vlan10']})), ['vlan20']);
    for (const value of [null, 'vlan10', 7, {interfaces: 'vlan10'}]) assert.deepEqual(plain(api.relayInterfaces(value)), []);
    assert.deepEqual(readiness().lines, ['odd · ACC_40 (vlan 40): VLAN OK (vlan_unique: bare) · relay not found (may be intentional)']);
});

// Step 5 counts ARP entries in the VRF the device puts the target VLAN in
test('the ARP check finds the VRF of a VLAN the host defines in vlan_unique', async () => {
    const elements = {};
    const context = vm.createContext({
        encodeURIComponent, Date,
        $: id => elements[id] || (elements[id] = {textContent: ''}),
        appliedPlan: {changes: {tor: {applied: [{section: 'interfaces', name: 'swp1', old: 'ACC_20', new: 'ACC_40'}]}}},
        fetch: async () => ({json: async () => ({success: true, table: {
            arp: [{vrf: 'mgmt-a'}, {vrf: 'mgmt-a'}, {vrf: 'default'}], _collection: {checked_at: 'now'}}})}),
    });
    vm.runInContext(`let deviceData = ${JSON.stringify({tor: TOR})}, portProfiles = ${JSON.stringify(PORT_PROFILES)},
        vlanProfilesData = ${JSON.stringify(VLAN_PROFILES)};`
        + fragment('    function profileInfo(', '    function buildMappingUI(')
        + fragment('    async function checkArpInTargetVrfs(', '    async function rollbackPlan('), context);
    await context.checkArpInTargetVrfs(['tor']);
    assert.equal(elements['c5-arp'].textContent, 2);
    assert.match(elements['arp-note'].textContent, /^tor: 2 ARP in mgmt-a \(as of now\)/);
});
