// Fabric Migration: a plan taken over by resumeDeployJob() after a reload
// during a deploy is verified with the same profile tables as a plan loaded
// from Saved Plans, and a port whose profile is not in the tables is not judged.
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

const PROFILES = {
    ACC_20: {sw_port_mode: 'access', access_vlan: 20},
    ACC_50: {sw_port_mode: 'access', access_vlan: 50},
    TRUNK: {sw_port_mode: 'trunk'},
};
const MOVE = {section: 'interfaces', name: 'swp2', old: 'ACC_20', new: 'ACC_50'};
const REMOVAL = {section: 'interfaces', name: 'swp3', old: 'ACC_50', new: ''};

// A freshly loaded page whose localStorage still holds the running deploy job.
function resumedPage(applied, live, {device = {success: true, port_profiles: PROFILES, vlan_profiles: {}}, gate = null} = {}) {
    const elements = {}, lookups = [], commands = [];
    const store = {job: JSON.stringify({job_id: 'job-1', plan: {id: 'plan-1', name: 'move', changes: {leaf1: {applied}}}})};
    const context = vm.createContext({
        console, encodeURIComponent,
        appliedPlan: null, deviceData: {}, portProfiles: {}, vlanProfilesData: {},
        DEPLOY_JOB_KEY: 'job',
        localStorage: {getItem: k => store[k] ?? null, removeItem: k => { delete store[k]; }},
        $: id => elements[id] || (elements[id] = {innerHTML: '', textContent: '', disabled: true, style: {}}),
        escapeHtml: value => String(value == null ? '' : value),
        showAlert() {}, showLoading() {}, goStep() {}, termAppend() {}, closePlansModal() {},
        pollDeployStatus: async () => {}, checkArpInTargetVrfs: async () => {},
        fetch: async url => {
            const query = new URLSearchParams(String(url).split('?')[1]);
            if (query.get('action') === 'get-device') {
                lookups.push(query.get('hostname'));
                await gate;
                if (device instanceof Error) throw device;
                return {json: async () => device};
            }
            if (query.get('action') === 'run-device-command') {
                commands.push(Object.keys(context.portProfiles).length);
                return {json: async () => ({success: true, output: live})};
            }
            throw new Error('Unexpected action: ' + query.get('action'));
        },
    });
    for (const [start, end] of [
        ['    async function fetchPool(', '    // ---------- Description tokenizer'],
        ['    function profileInfo(', '    function buildMappingUI('],
        ['    function planDevices()', '    function buildDeployScope()'],
        ['    function resumeDeployJob()', '    async function runDeploy()'],
        ['    function parseBridgeVlan(', '    async function checkArpInTargetVrfs('],
        ['    async function loadPlan(id) {', '    // ---------- Rack patterns'],
    ]) vm.runInContext(fragment(start, end), context);
    const rows = () => [...elements['verify-table-body'].innerHTML.matchAll(
        /<td class="mono">([^<]*)<\/td>\s*<td class="mono">([^<]*)<\/td>\s*<td class="mono">([^<]*)<\/td>\s*<td><span class="status-pill [^"]*">([^<]*)<\/span>/g)]
        .map(m => m.slice(1, 5));
    return {context, elements, lookups, commands, rows};
}
const bridge = (...ports) => 'port  vlan-id\n' + ports.map(([port, vlan]) => `${port}  ${vlan} PVID Egress Untagged\n`).join('');

test('a plan resumed after a reload is verified against the profile tables', async () => {
    const {context, elements, lookups, rows} = resumedPage([MOVE], bridge(['swp2', 50]));
    context.resumeDeployJob();
    assert.equal(context.appliedPlan.id, 'plan-1');
    assert.equal(elements['rollback-btn'].disabled, false);
    await context.runVerification();
    assert.deepEqual(lookups, ['leaf1']);
    assert.deepEqual(rows(), [['swp2', '50', '50', 'PASS']]);
    assert.equal(elements['c5-pass'].textContent, '1/1');
});

test('verification waits for the tables of the resumed plan', async () => {
    let open;
    const gate = new Promise(resolve => { open = resolve; });
    const {context, commands, rows} = resumedPage([MOVE], bridge(['swp2', 50]), {gate});
    context.resumeDeployJob();
    const verifying = context.runVerification();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(commands, [], 'the switches were asked before the profile tables were there');
    open();
    await verifying;
    assert.deepEqual(commands, [Object.keys(PROFILES).length]);
    assert.deepEqual(rows(), [['swp2', '50', '50', 'PASS']]);
});

test('a resumed plan whose deploy did not take is reported as not migrated', async () => {
    const {context, rows} = resumedPage([MOVE], bridge(['swp2', 20]));
    context.resumeDeployJob();
    await context.runVerification();
    assert.deepEqual(rows(), [['swp2', '50', '20', 'NOT MIGRATED (still on old VLAN - deploy pending?)']]);
});

test('a resumed removal is not reported as removed while the port is still in the old VLAN', async () => {
    const {context, elements, rows} = resumedPage([REMOVAL], bridge(['swp3', 50]));
    context.resumeDeployJob();
    await context.runVerification();
    assert.deepEqual(rows(), [['swp3', '-', '50', 'STILL ON OLD VLAN (deploy pending?)']]);
    assert.equal(elements['c5-pass'].textContent, '0/1');
});

for (const [name, device] of [['is refused', {success: false, error: 'Device file not found'}],
                              ['fails', new TypeError('Failed to fetch')]]) {
    test(`verification does not judge a port when the lookup of its device ${name}`, async () => {
        const {context, elements, rows} = resumedPage([MOVE, REMOVAL], bridge(['swp2', 50], ['swp3', 50]), {device});
        context.resumeDeployJob();
        await context.runVerification();
        assert.deepEqual(rows(), [
            ['swp2', '-', '-', 'NO DATA - port profile ACC_50 is not in the loaded profile tables'],
            ['swp3', '-', '50', 'NO DATA - port profile ACC_50 is not in the loaded profile tables']]);
        assert.equal(elements['c5-pass'].textContent, '0/2');
        assert.equal(elements['c5-warn'].textContent, 2);
    });
}

test('known profiles keep their verdicts', async () => {
    const {context, rows} = resumedPage([
        {section: 'interfaces', name: 'swp4', old: 'ACC_20', new: 'TRUNK'},
        {section: 'interfaces', name: 'swp5', old: 'ACC_50', new: ''},
        {section: 'interfaces', name: 'swp6', old: 'ACC_50', new: ''},
        // The profile a port came from may have been deleted since the Apply
        {section: 'interfaces', name: 'swp7', old: 'DELETED', new: 'ACC_50'},
    ], bridge(['swp4', 1], ['swp5', 1], ['swp7', 50]));
    context.resumeDeployJob();
    await context.runVerification();
    assert.deepEqual(rows(), [
        ['swp4', '-', '-', 'SKIP (target is not an access profile)'],
        ['swp5', '-', '1', 'REMOVED'],
        ['swp6', '-', '-', 'REMOVED (port not in bridge)'],
        ['swp7', '50', '50', 'PASS']]);
});

test('a page without a running deploy job loads nothing', async () => {
    const {context, lookups} = resumedPage([MOVE], '');
    context.localStorage.removeItem('job');
    context.resumeDeployJob();
    assert.equal(context.appliedPlan, null);
    assert.deepEqual(lookups, []);
});
