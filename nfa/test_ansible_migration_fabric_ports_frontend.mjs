import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-migration.html', import.meta.url), 'utf8');
function fragment(start, end) { return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))); }

// Runs the page's loadPorts() for one device against a canned get-device reply.
async function loadPorts(reply) {
    const alerts = [];
    const context = vm.createContext({
        encodeURIComponent, fetch: async () => ({ json: async () => reply }),
        showLoading() {}, showAlert: (message, title) => alerts.push([title, message]), loadDesignFacets: async () => {},
        renderProfileChips() {}, renderFacets() {}, renderPortTable() {},
    });
    vm.runInContext(`
        let deviceData = {}, portProfiles = {}, vlanProfilesData = {}, portRows = [], activeProfiles = null,
            excludedCount = 0, facetShapes = null, facetRacks = null, facetSUs = null;
        const facetRanges = { pmin: '', pmax: '', omin: '', omax: '' };
        const facetExpanded = new Set();
        const selectedDevices = new Set(['leaf1']);
        ` + fragment('    async function fetchPool(', '    // ---------- Description tokenizer')
          + fragment('    function peerOf(desc)', '    async function loadPorts()')
          + fragment('    async function loadPorts()', '    // ---------- P2P design enrichment')
          + '; globalThis.state = () => ({ portRows, excludedCount });', context);
    await context.loadPorts();
    assert.deepEqual(alerts, []);
    return JSON.parse(JSON.stringify(context.state()));  // out of the vm realm
}

const config = {
    vrfs: { default: { bgp: { bgp_profile: 'UL' } }, tenant: { bgp: { peers: { '10.0.0.2': {}, swp7: {} } } } },
    bonds: { bond1: { bond_members: ['swp3'] }, bond9: {} },
    interfaces: {
        swp1: { description: 'host-1' }, swp2: { description: 'host-2', sw_port_profile: 'P' }, swp3: {},
        swp7: { description: 'to_fw' }, swp10: { ip: '10.1.1.1/31' }, swp41: { breakout: '2x' },
        swp41s0: { description: 'to_spine-01' }, eth0: {},
    },
};
const UNDERLAY = 'BGP unnumbered peer in vrf default';

test('the fabric ports the server names are not listed, interfaces and bonds alike', async () => {
    const { portRows, excludedCount } = await loadPorts({
        success: true, config, port_profiles: { P: {} }, vlan_profiles: {},
        fabric_ports: { swp41s0: UNDERLAY, swp7: 'BGP unnumbered peer in vrf tenant', bond9: UNDERLAY },
    });
    assert.deepEqual(portRows.map(r => [r.section, r.name, r.managed]),
        [['bonds', 'bond1', false], ['interfaces', 'swp1', false], ['interfaces', 'swp2', true]]);
    assert.equal(excludedCount, 7);
});

test('a fabric port that already carries a profile stays listed for Migrate mode', async () => {
    const { portRows } = await loadPorts({
        success: true, config, port_profiles: { P: {} }, vlan_profiles: {}, fabric_ports: { swp2: UNDERLAY },
    });
    assert.deepEqual(portRows.filter(r => r.managed).map(r => [r.name, r.profile]), [['swp2', 'P']]);
});

test('a reply without fabric_ports still loads and still hides the peers host_vars names', async () => {
    const { portRows, excludedCount } = await loadPorts({ success: true, config, port_profiles: {}, vlan_profiles: {} });
    // Peers that only bgp_profiles names (swp41s0) are known to the server
    // alone; the mapping-form host_vars peer swp7 is excluded by the page.
    assert.deepEqual(portRows.filter(r => !r.managed).map(r => r.name), ['bond1', 'bond9', 'swp1', 'swp41s0']);
    assert.equal(excludedCount, 5);
});

test('the page says that fabric uplinks are excluded', () => {
    assert.ok(source.includes('L3 ports, fabric uplinks (BGP unnumbered peers, MLAG peerlink members), ' +
        'bond members and breakout parents are excluded.'));
    assert.ok(source.includes('interface(s)/bond(s) excluded (L3 / fabric uplinks / bond members / breakout parents / mgmt).'));
});
