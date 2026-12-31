// Fabric Migration, Load Ports: a device with <host>.yaml and <host>.yml is
// named with the warning get-device sends, because Apply refuses it.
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

// Runs the real loadPorts() against canned get-device replies.
function page(replies) {
    const elements = {};
    const $ = id => elements[id] || (elements[id] = {textContent: '', innerHTML: '', value: '', classList: {add() {}, remove() {}, toggle() {}}});
    const alerts = [];
    const context = vm.createContext({
        console, encodeURIComponent, $,
        fetch: async url => {
            if (url.includes('get-p2p-enrichment')) return {json: async () => ({success: false})};
            return {json: async () => replies[decodeURIComponent(url.split('hostname=')[1])]};
        },
        showAlert: (message, title) => alerts.push([title, message]), showLoading() {},
        renderProfileChips() {}, renderFacets() {}, escapeHtml: value => String(value == null ? '' : value),
    });
    vm.runInContext(`
        let deviceData = {}, portProfiles = {}, vlanProfilesData = {}, portRows = [], activeProfiles = null, mappings = {},
            excludedCount = 0, facetShapes = null, facetRacks = null, facetSUs = null, mode = 'migrate', portFilterRe = null,
            design = null, designName = '';
        const facetRanges = {pmin: '', pmax: '', omin: '', omax: ''};
        const facetExpanded = new Set();
        const selectedDevices = new Set();
        const designRackOf = () => '(none)', designSUOf = () => '(none)';
        function distinctProfiles(rows) { return new Set(rows.map(r => r.profile)); }
        ` + fragment('    async function fetchPool(', '    // ---------- Description tokenizer')
          + fragment('    function peerOf(desc)', '    function rowsOfMode()')
          + fragment('    function rowsOfMode()', '    async function setMode(')
          + fragment('    function rowVisible(r)', '    // ---------- Step 2: mapping')
          + `; globalThis.state = {select: h => selectedDevices.add(h),
                get rows() { return portRows.map(r => r.device + '/' + r.name); }};`, context);
    const load = async (...hosts) => {
        for (const host of hosts) context.state.select(host);
        await context.loadPorts();
        return JSON.parse(JSON.stringify(context.state.rows));
    };
    return {load, alerts};
}
const leaf = (extra = {}) => ({success: true, port_profiles: {}, vlan_profiles: {}, host_vars_warning: null,
    config: {interfaces: {swp1: {sw_port_profile: 'ACCESS_A'}}}, ...extra});
const warning = host => `${host} has two host_vars files: ${host}.yaml and ${host}.yml. Ansible loads only ` +
    `${host}.yml; NFA shows and edits ${host}.yaml, so this page and any change made here do not reach the ` +
    'generated config. Merge them into one file and delete the other.';
const ONE = '\n\nApply to host_vars skips this device until Ansible loads the file NFA edits.';

test('a device with two host_vars files is named after the load', async () => {
    const {load, alerts} = page({'leaf-01': leaf({host_vars_warning: warning('leaf-01')}), 'leaf-02': leaf()});
    // Its ports stay listed: the page shows what get-device read
    assert.deepEqual(await load('leaf-01', 'leaf-02'), ['leaf-01/swp1', 'leaf-02/swp1']);
    assert.deepEqual(alerts, [['host_vars Warning', warning('leaf-01') + ONE]]);
});

test('a port that carries sub-interfaces is no free port', async () => {
    // swp10 of a border leaf goes to a firewall with swp10.710; "Select filtered" made it an access port of the servers
    const {load} = page({'leaf-01': leaf({config: {interfaces: {swp1: {sw_port_profile: 'ACCESS_A'}, swp10: {subinterfaces: {710: {vrf: 'BLUE'}}}}}})});
    assert.deepEqual(await load('leaf-01'), ['leaf-01/swp1']);
});

test('a device whose ports come from a file of its group is named', async () => {
    // leaf-04 has one bond in its own file: it was listed with that alone, and nothing said that its ports are missing
    const {load, alerts} = page({'leaf-01': leaf(), 'leaf-02': leaf({config: {bgp: {}}}), 'leaf-03': leaf({config: null}), 'leaf-04': leaf({config: {bonds: {}}})});
    assert.deepEqual(await load('leaf-01', 'leaf-02', 'leaf-03', 'leaf-04'), ['leaf-01/swp1']);
    assert.deepEqual(alerts, [['group_vars Warning', 'No ports in host_vars, so the ports of these devices are not listed: leaf-02, leaf-03, leaf-04. ' +
        'Ports that a device has from group_vars are changed in that file, in Fabric Editor.']]);
});

test('several such devices are listed one by one', async () => {
    const {load, alerts} = page({'leaf-01': leaf({host_vars_warning: warning('leaf-01')}),
                                 'leaf-02': leaf({host_vars_warning: warning('leaf-02')})});
    await load('leaf-01', 'leaf-02');
    assert.deepEqual(alerts, [['host_vars Warning', warning('leaf-01') + '\n\n' + warning('leaf-02') +
        '\n\nApply to host_vars skips these devices until Ansible loads the file NFA edits.']]);
});

test('a device whose variables are in a host_vars directory is named with its own warning', async () => {
    // No <host>.yaml: the device has no rows, and there is no second file to remove
    const text = 'leaf-03 keeps its variables in host_vars/leaf-03/, which NFA does not read. What this page shows ' +
        'is not what Ansible loads, and a change made here is refused: Ansible ignores leaf-03.yaml next to host_vars/leaf-03/.';
    const {load, alerts} = page({'leaf-03': leaf({host_vars_warning: text, config: {}}), 'leaf-02': leaf()});
    assert.deepEqual(await load('leaf-03', 'leaf-02'), ['leaf-02/swp1']);
    assert.deepEqual(alerts, [['host_vars Warning', text + ONE]]);
});

test('a device that failed to load and a device with two files share one alert', async () => {
    const {load, alerts} = page({'leaf-01': leaf({host_vars_warning: warning('leaf-01')}), 'leaf-02': {success: false}});
    assert.deepEqual(await load('leaf-01', 'leaf-02'), ['leaf-01/swp1']);
    assert.deepEqual(alerts, [['Partial Load', 'Failed to load: leaf-02\n\n' + warning('leaf-01') + ONE]]);
});

test('a device whose groups disagree is named, without the sentence about its own file', async () => {
    const text = 'Conflicting inherited vrfs for leaf-01.';
    const {load, alerts} = page({'leaf-01': leaf({inherited_warning: text}), 'leaf-02': leaf()});
    assert.deepEqual(await load('leaf-01', 'leaf-02'), ['leaf-01/swp1', 'leaf-02/swp1']);
    assert.deepEqual(alerts, [['group_vars Warning', text]]);
});

test('a load without such a device shows no alert, and a failed one keeps its text', async () => {
    const quiet = page({'leaf-01': leaf(), 'leaf-02': leaf({host_vars_warning: undefined})});
    await quiet.load('leaf-01', 'leaf-02');
    assert.deepEqual(quiet.alerts, []);
    const partial = page({'leaf-01': leaf(), 'leaf-02': {success: false}});
    await partial.load('leaf-01', 'leaf-02');
    assert.deepEqual(partial.alerts, [['Partial Load', 'Failed to load: leaf-02']]);
});
