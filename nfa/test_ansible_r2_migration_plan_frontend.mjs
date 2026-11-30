// Fabric Migration, what the page shows after the active plan changes:
// Step 1 follows an Apply and a Rollback, a second Apply names the plan and
// the devices it takes out of the deploy scope, and the "Loaded plan" banner
// and device counts describe the plan that is actually active.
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
// values built inside the vm belong to another realm: compare plain copies
const plain = value => JSON.parse(JSON.stringify(value));

// Runs applyPlan() / rollbackPlan() / loadPlan() against queued replies and
// counts the Step 1 redraws.
function page(replies, globals = {}) {
    const elements = {}, alerts = [], steps = [], redraws = {n: 0};
    const context = vm.createContext({
        appliedPlan: null, currentPlan: null, portRows: [], deviceData: {}, portProfiles: {}, vlanProfilesData: {},
        $: id => elements[id] || (elements[id] = {innerHTML: '', value: 'move', disabled: true, checked: false, style: {}}),
        escapeHtml: value => String(value == null ? '' : value), encodeURIComponent,
        fetch: async () => ({json: async () => replies.shift()}),
        confirmAsync: async () => true,
        showAlert: (message, title) => alerts.push({title, message}),
        showLoading() {}, goStepRefresh() {}, buildPreview() {}, goStep: n => steps.push(n), closePlansModal() {},
        refreshStep1: () => { redraws.n++; },
        ...globals,
    });
    for (const [start, end] of [
        ['    async function fetchPool(', '    // ---------- Description tokenizer'],
        ['    async function applyPlan(dryRun)', '    // ---------- Step 4: generate'],
        ['    function planDevices()', '    function buildDeployScope()'],
        ['    async function rollbackPlan()', '    // ---------- Saved plans'],
        ['    async function loadPlan(id) {', '    // ---------- Rack patterns'],
    ]) vm.runInContext(fragment(start, end), context);
    return {context, elements, alerts, steps, redraws};
}
const entry = (name, old = 'A', target = 'B', device = 'leaf1') => ({device, section: 'interfaces', name, old, new: target});
const row = (name, profile, managed = true, checked = false) => ({device: 'leaf1', section: 'interfaces', name, profile, managed, checked});
const skip = name => ({section: 'interfaces', name, reason: 'current profile is C, expected B'});
const shown = rows => rows.map(r => [r.name, r.profile, r.managed, r.checked]);
const ok = (planId, device, extra = {}) => ({success: true, plan_id: planId, total_applied: 1, total_skipped: 0,
    results: {[device]: {applied: 1, skipped: []}}, ...extra});

// ---- Step 1 follows the rows ----

test('Apply redraws Step 1 once the rows carry the new profile', async () => {
    const atRedraw = [];
    const {context, redraws, alerts} = page([
        {success: true, plan_id: 'plan-1', total_applied: 1, total_skipped: 1, results: {leaf1: {applied: 1, skipped: [skip('swp2')]}}},
    ], {refreshStep1: () => { redraws.n++; atRedraw.push(shown(context.portRows)); }});
    context.portRows = [row('swp1', 'A', true, true), row('swp2', 'A', true, true)];
    context.currentPlan = {entries: [entry('swp1'), entry('swp2')], changes: {leaf1: {}}};
    await context.applyPlan(false);
    assert.deepEqual(alerts, []);
    assert.deepEqual(shown(context.portRows), [['swp1', 'B', true, false], ['swp2', 'A', true, true]]);
    assert.equal(redraws.n, 1);
    assert.deepEqual(atRedraw, [[['swp1', 'B', true, false], ['swp2', 'A', true, true]]]);
});

test('an Apply that writes nothing and a dry run do not redraw Step 1', async () => {
    const {context, redraws} = page([
        {success: true, dry_run: true, plan_id: null, total_applied: 1, total_skipped: 0, results: {leaf1: {applied: 1, skipped: []}}},
        {success: true, plan_id: null, total_applied: 0, total_skipped: 1, results: {leaf1: {applied: 0, skipped: [skip('swp1')]}}},
    ]);
    context.portRows = [row('swp1', 'A', true, true)];
    context.currentPlan = {entries: [entry('swp1')], changes: {leaf1: {}}};
    await context.applyPlan(true);
    await context.applyPlan(false);
    assert.deepEqual(shown(context.portRows), [['swp1', 'A', true, true]]);
    assert.equal(redraws.n, 0);
});

test('Rollback puts the reverted rows back and redraws Step 1', async () => {
    const {context, redraws} = page([
        {success: true, plan_id: 'plan-2', total_applied: 2, total_skipped: 1, results: {leaf1: {applied: 2, skipped: [skip('swp3')]}}},
    ], {appliedPlan: {id: 'plan-1', name: 'move', changes: {leaf1: {applied: [
        {section: 'interfaces', name: 'swp1', old: 'A', new: 'B'},
        {section: 'interfaces', name: 'swp2', old: '', new: 'B'},     // a first-time assignment
        {section: 'interfaces', name: 'swp3', old: 'A', new: 'B'}]}}}});
    context.portRows = [row('swp1', 'B'), row('swp2', 'B'), row('swp3', 'B'), row('swp4', 'B', true, true)];
    await context.rollbackPlan();
    assert.deepEqual(shown(context.portRows), [
        ['swp1', 'A', true, false],
        ['swp2', '', false, false],      // without a profile again: back in the Assign list
        ['swp3', 'B', true, false],      // not reverted by the server: keeps its row
        ['swp4', 'B', true, true]]);     // not part of the plan
    assert.equal(redraws.n, 1);
});

test('a Rollback that reverts nothing leaves the rows alone', async () => {
    const {context, redraws, alerts} = page([
        {success: true, plan_id: null, total_applied: 0, total_skipped: 1, results: {leaf1: {applied: 0, skipped: [skip('swp1')]}}},
    ], {appliedPlan: {id: 'plan-1', name: 'move', changes: {leaf1: {applied: [{section: 'interfaces', name: 'swp1', old: 'A', new: 'B'}]}}}});
    context.portRows = [row('swp1', 'B')];
    await context.rollbackPlan();
    assert.equal(alerts[0].title, 'Rollback Not Applied');
    assert.deepEqual(shown(context.portRows), [['swp1', 'B', true, false]]);
    assert.equal(redraws.n, 0);
});

test('a plan loaded from Saved Plans rolls back without rows on the page', async () => {
    const {context, redraws, alerts} = page([
        {success: true, plan_id: 'plan-2', total_applied: 1, total_skipped: 0, results: {leaf1: {applied: 1, skipped: []}}},
    ], {appliedPlan: {id: 'plan-1', name: 'move', changes: {leaf1: {applied: [{section: 'interfaces', name: 'swp1', old: 'A', new: 'B'}]}}}});
    await context.rollbackPlan();
    assert.equal(alerts[0].title, 'Rollback Applied');
    assert.deepEqual(context.portRows, []);
    assert.equal(redraws.n, 1);
});

// The real Step 1 functions: chips, table and counters after Apply and Rollback.
function stepOne(replies) {
    const elements = {}, alerts = [];
    const $ = id => elements[id] || (elements[id] = {innerHTML: '', textContent: '', value: '', disabled: true, style: {}});
    const context = vm.createContext({
        $, escapeHtml: value => String(value == null ? '' : value),
        fetch: async () => ({json: async () => replies.shift()}),
        confirmAsync: async () => true, showAlert: (message, title) => alerts.push(title),
        showLoading() {}, goStepRefresh() {}, buildPreview() {}, goStep() {}, renderFacets() {},
    });
    vm.runInContext(`
        let portRows = [], activeProfiles = null, facetShapes = null, facetRacks = null, facetSUs = null,
            mode = 'migrate', portFilterRe = null, excludedCount = 0, appliedPlan = null, currentPlan = null;
        const facetRanges = {pmin: '', pmax: '', omin: '', omax: ''};
        const selectedDevices = new Set();
        const designRackOf = () => '(none)', designSUOf = () => '(none)';
        ` + fragment('    function rowsOfMode()', '    async function setMode(')
          + fragment('    function distinctProfiles(rows)', '    let portFilterRe = null;')
          + fragment('    function rowVisible(r)', '    // ---------- Step 2: mapping')
          + fragment('    async function applyPlan(dryRun)', '    // ---------- Step 4: generate')
          + fragment('    function planDevices()', '    function buildDeployScope()')
          + fragment('    async function rollbackPlan()', '    // ---------- Saved plans')
          + `; globalThis.state = {
                load: rows => { portRows = rows; rows.forEach((r, i) => { r.idx = i; }); renderProfileChips(); renderPortTable(); },
                plan: entries => { currentPlan = {entries, changes: {leaf1: {}}}; },
                get chipFilter() { return activeProfiles && [...activeProfiles]; }};`, context);
    const table = () => [...$('port-table-body').innerHTML.matchAll(
        /<input type="checkbox" (checked)?[^>]*><\/td>\s*<td>[^<]*<\/td>\s*<td class="mono">([^<\s]*)[\s\S]*?<span class="pbadge p-cur">([^<]*)</g)]
        .map(m => [m[2], m[3], !!m[1]]);
    const chips = () => [...$('profile-chips').innerHTML.matchAll(/<span class="chip (on)?"[^>]*>([^<]*)</g)].map(m => [m[2], !!m[1]]);
    return {context, $, table, chips, alerts};
}

test('Step 1 shows the applied and the rolled-back profiles, with every profile chip on', async () => {
    const {context, $, table, chips, alerts} = stepOne([
        {success: true, plan_id: 'plan-1', total_applied: 3, total_skipped: 0, results: {leaf1: {applied: 3, skipped: []}}},
        {success: true, plan_id: 'plan-2', total_applied: 3, total_skipped: 0, results: {leaf1: {applied: 3, skipped: []}}},
    ]);
    context.state.load([row('swp1', 'A', true, true), row('swp2', 'A', true, true), row('swp3', 'B'),
                        row('swp4', '', false, true)]);
    context.toggleProfileChip('B');                 // only profile A is listed
    assert.deepEqual(table(), [['swp1', 'A', true], ['swp2', 'A', true]]);
    context.state.plan([entry('swp1', 'A', 'C'), entry('swp2', 'A', 'C'), entry('swp4', '', 'C')]);

    await context.applyPlan(false);
    assert.deepEqual(alerts, []);
    assert.equal(context.state.chipFilter, null);
    assert.deepEqual(chips(), [['B (1)', true], ['C (3)', true]]);
    assert.deepEqual(table(), [['swp1', 'C', false], ['swp2', 'C', false], ['swp3', 'B', false], ['swp4', 'C', false]]);
    assert.equal($('c1-checked').textContent, 0);
    assert.equal($('unmanaged-note').textContent, '');

    await context.rollbackPlan();
    assert.deepEqual(alerts, ['Rollback Applied']);
    assert.deepEqual(chips(), [['A (2)', true], ['B (1)', true]]);
    assert.deepEqual(table(), [['swp1', 'A', false], ['swp2', 'A', false], ['swp3', 'B', false]]);
    // The rolled-back first-time assignment is an unassigned port again
    assert.equal($('unmanaged-note').textContent, '1 port(s) without sw_port_profile are in Assign mode.');
});

// ---- A rolled-back port that Load Ports lists only with a profile ----

test('a Rollback takes a row off the list when Load Ports would not list the port without a profile', async () => {
    const {context, redraws} = page([
        {success: true, plan_id: 'plan-2', total_applied: 3, total_skipped: 1, results: {leaf1: {applied: 3, skipped: [skip('swp50')]}}},
    ], {excludedCount: 4, appliedPlan: {id: 'plan-1', name: 'move', changes: {leaf1: {applied: [
        {section: 'interfaces', name: 'swp2', old: '', new: 'B'},
        {section: 'interfaces', name: 'swp49', old: null, new: 'B'},     // an uplink that an old plan gave a profile
        {section: 'interfaces', name: 'swp50', old: '', new: 'B'},       // not reverted by the server
        {section: 'interfaces', name: 'swp51', old: 'A', new: 'B'}]}}}});
    const uplink = (name, checked = false) => ({...row(name, 'B', true, checked), notOffered: true});
    context.portRows = [row('swp1', 'B'), {...row('swp2', 'B'), notOffered: false}, uplink('swp49', true), uplink('swp50'),
                        uplink('swp51'), row('swp52', 'B', true, true)];
    context.portRows.forEach((r, i) => { r.idx = i; });
    await context.rollbackPlan();
    assert.deepEqual(shown(context.portRows), [
        ['swp1', 'B', true, false],
        ['swp2', '', false, false],      // an ordinary port: back in the Assign list
        // swp49 is gone: without its profile an uplink is not profile material
        ['swp50', 'B', true, false],     // keeps its profile, so it keeps its row
        ['swp51', 'A', true, false],     // reverted to a profile: still listed
        ['swp52', 'B', true, true]]);
    // The checkboxes address the rows by position
    assert.deepEqual(plain(context.portRows.map(r => r.idx)), [0, 1, 2, 3, 4]);
    assert.equal(context.excludedCount, 5);
    assert.equal(redraws.n, 1);
});

// The real Load Ports, Rollback and Step 1 on one get-device reply.
async function loadThenRollback(config, fabricPorts, appliedEntries) {
    const elements = {}, alerts = [];
    const $ = id => elements[id] || (elements[id] = {innerHTML: '', textContent: '', value: '', disabled: true, style: {}});
    const context = vm.createContext({
        $, encodeURIComponent, escapeHtml: value => String(value == null ? '' : value),
        fetch: async url => ({json: async () => {
            if (url.includes('get-device')) return {success: true, config, fabric_ports: fabricPorts, port_profiles: {A: {}}, vlan_profiles: {}};
            if (url.includes('get-p2p-enrichment')) return {success: false};
            return {success: true, plan_id: 'plan-2', total_applied: appliedEntries.length, total_skipped: 0,
                    results: {leaf1: {applied: appliedEntries.length, skipped: []}}};
        }}),
        confirmAsync: async () => true, showAlert: (message, title) => alerts.push(title),
        showLoading() {}, goStepRefresh() {}, goStep() {}, renderFacets() {},
    });
    vm.runInContext(`
        let deviceData = {}, portProfiles = {}, vlanProfilesData = {}, portRows = [], activeProfiles = null, mappings = {},
            excludedCount = 0, facetShapes = null, facetRacks = null, facetSUs = null, mode = 'migrate', portFilterRe = null,
            design = null, designName = '', currentPlan = null,
            appliedPlan = {id: 'old-plan', name: 'old', changes: {leaf1: {applied: ${JSON.stringify(appliedEntries)}}}};
        const facetRanges = {pmin: '', pmax: '', omin: '', omax: ''};
        const facetExpanded = new Set();
        const selectedDevices = new Set(['leaf1']);
        const designRackOf = () => '(none)', designSUOf = () => '(none)';
        ` + fragment('    async function fetchPool(', '    // ---------- Description tokenizer')
          + fragment('    function peerOf(desc)', '    function rowsOfMode()')
          + fragment('    function rowsOfMode()', '    async function setMode(')
          + fragment('    function distinctProfiles(rows)', '    let portFilterRe = null;')
          + fragment('    function rowVisible(r)', '    // ---------- Step 2: mapping')
          + fragment('    function planDevices()', '    function buildDeployScope()')
          + fragment('    async function rollbackPlan()', '    // ---------- Saved plans')
          + `; globalThis.state = {
                assignMode: () => { mode = 'assign'; renderPortTable(); },
                get rows() { return portRows.map(r => [r.name, r.profile, r.managed, r.idx]); }};`, context);
    // port names of the table on screen, each with the portRows index its checkbox writes to
    const table = () => [...$('port-table-body').innerHTML.matchAll(
        /onchange="portRows\[(\d+)\]\.checked[^>]*><\/td>\s*<td>[^<]*<\/td>\s*<td class="mono">([^<\s]*)/g)].map(m => [m[2], +m[1]]);
    await context.loadPorts();
    const before = plain(context.state.rows);
    await context.rollbackPlan();
    assert.deepEqual(alerts, ['Rollback Applied']);
    context.state.assignMode();
    return {before, rows: plain(context.state.rows), table: table(), note: $('unmanaged-note').textContent};
}

test('after a Rollback, Assign mode offers what a fresh Load Ports would offer', async () => {
    const removal = name => ({section: 'interfaces', name, old: null, new: 'A'});
    const config = {interfaces: {
        swp1: {description: 'host-1', sw_port_profile: 'A'},
        swp2: {description: 'routed', sw_port_profile: 'A', ip: '192.0.2.1/31'},
        swp3: {description: 'host-3'},
        swp4: {description: 'in a vrf', sw_port_profile: 'A', vrf: 'red'},
        swp49: {description: 'to_spine-01', sw_port_profile: 'A'},
        swp5: {description: 'host-5', sw_port_profile: 'A'}}};
    const {before, rows, table, note} = await loadThenRollback(config, {swp49: 'BGP unnumbered peer in vrf default'},
        ['swp1', 'swp2', 'swp4', 'swp49'].map(removal));
    // With their profile all of them are listed for Migrate mode
    assert.deepEqual(before, [['swp1', 'A', true, 0], ['swp2', 'A', true, 1], ['swp3', '', false, 2], ['swp4', 'A', true, 3],
                              ['swp5', 'A', true, 4], ['swp49', 'A', true, 5]]);
    // Without it only the ordinary port is assignable; the L3 ports and the uplink leave the list
    assert.deepEqual(rows, [['swp1', '', false, 0], ['swp3', '', false, 1], ['swp5', 'A', true, 2]]);
    assert.deepEqual(table, [['swp1', 0], ['swp3', 1]]);
    assert.equal(note, '1 port(s) already carrying a profile are in Migrate mode.  ' +
        '3 interface(s)/bond(s) excluded (L3 / fabric uplinks / bond members / breakout parents / mgmt).');
});

// ---- A second Apply replaces the active plan ----

test('a second Apply that writes says which plan and devices left the deploy scope', async () => {
    const {context, elements} = page([ok('plan-1', 'leaf1'), ok('plan-2', 'leaf2'), ok('plan-3', 'leaf2'),
        ok(null, 'leaf3', {dry_run: true})]);
    const box = () => elements['apply-results'].innerHTML;

    context.currentPlan = {entries: [entry('swp1')], changes: {leaf1: {}}};
    await context.applyPlan(false);
    assert.match(box(), /note-box good/);
    assert.doesNotMatch(box(), /replaces the earlier plan/);

    context.currentPlan = {entries: [entry('swp7', 'A', 'B', 'leaf2')], changes: {leaf2: {}}};
    await context.applyPlan(false);
    assert.equal(context.appliedPlan.id, 'plan-2');
    assert.deepEqual(plain(context.planDevices()), ['leaf2']);
    assert.match(box(), /note-box warn/);
    assert.ok(box().includes('<br><b>This plan replaces the earlier plan <span class="mono">plan-1</span> as the active plan:</b> ' +
        'Diff, Deploy, Verify and Rollback now cover the new plan only. ' +
        '<b>No longer in the Diff / Deploy scope: leaf1.</b> ' +
        'The host_vars changes of the earlier plan stay in place there. If they are not deployed yet, ' +
        'reopen that plan with Saved Plans &rarr; Load and deploy it from Step 4.<br>'), box());

    // The same device again: it is deployed with the new plan, nothing leaves the scope
    context.currentPlan = {entries: [entry('swp8', 'A', 'B', 'leaf2')], changes: {leaf2: {}}};
    await context.applyPlan(false);
    assert.ok(box().includes('replaces the earlier plan <span class="mono">plan-2</span> as the active plan:</b> ' +
        'Diff, Deploy, Verify and Rollback now cover the new plan only.<br>'), box());
    assert.doesNotMatch(box(), /No longer in the Diff \/ Deploy scope/);

    context.currentPlan = {entries: [entry('swp1', 'A', 'B', 'leaf3')], changes: {leaf3: {}}};
    await context.applyPlan(true);
    assert.doesNotMatch(box(), /replaces the earlier plan/);
    assert.match(box(), /note-box good/);
    assert.equal(context.appliedPlan.id, 'plan-3');
});

test('an earlier plan without a saved record is sent to Fabric Deploy', async () => {
    const {context, elements} = page([ok('plan-2', 'leaf2')], {appliedPlan: {id: null, name: 'first move',
        changes: {leaf1: {applied: [{section: 'interfaces', name: 'swp1', old: 'A', new: 'B'}]}, leaf9: {applied: []}}}});
    context.currentPlan = {entries: [entry('swp7', 'A', 'B', 'leaf2')], changes: {leaf2: {}}};
    await context.applyPlan(false);
    const box = elements['apply-results'].innerHTML;
    assert.ok(box.includes('replaces the earlier plan <span class="mono">first move</span> as the active plan:'), box);
    // leaf9 had no applied port in the earlier plan, so it never was in the scope
    assert.ok(box.includes('<b>No longer in the Diff / Deploy scope: leaf1.</b> ' +
        'The host_vars changes of the earlier plan stay in place there. If they are not deployed yet, ' +
        'deploy those devices from Fabric Deploy (that plan has no saved record to reopen).<br>'), box);
});

// ---- The "Loaded plan" banner belongs to the plan that was loaded ----

const BANNER = {innerHTML: '<b>Loaded plan:</b> plan-1', style: {display: 'block'}};
const loaded = (...names) => ({id: 'plan-1', name: 'move', changes: {leaf1: {applied:
    names.map(name => ({section: 'interfaces', name, old: 'A', new: 'B'}))}}});
function withBanner(replies, globals) {
    const run = page(replies, globals);
    run.banner = run.elements['loaded-plan-banner'] = {innerHTML: BANNER.innerHTML, style: {...BANNER.style}};
    return run;
}

test('a Rollback that is written takes the banner of the loaded plan away', async () => {
    const {context, banner} = withBanner([ok('plan-2', 'leaf1')], {appliedPlan: loaded('swp1')});
    await context.rollbackPlan();
    assert.equal(context.appliedPlan.id, 'plan-2');
    assert.deepEqual(banner, {innerHTML: '', style: {display: 'none'}});
});

test('a Rollback that reverts nothing keeps the banner: the plan stays loaded', async () => {
    const {context, banner, alerts} = withBanner([
        {success: true, plan_id: null, total_applied: 0, total_skipped: 1, results: {leaf1: {applied: 0, skipped: [skip('swp1')]}}},
    ], {appliedPlan: loaded('swp1')});
    await context.rollbackPlan();
    assert.match(alerts[0].message, /The plan stays loaded\.$/);
    assert.equal(context.appliedPlan.id, 'plan-1');
    assert.deepEqual(banner, BANNER);
});

test('only an Apply that writes takes the banner away', async () => {
    const {context, banner} = withBanner([
        ok(null, 'leaf1', {dry_run: true}),
        {success: true, plan_id: null, total_applied: 0, total_skipped: 1, results: {leaf1: {applied: 0, skipped: [skip('swp2')]}}},
        ok('plan-2', 'leaf1'),
    ], {appliedPlan: loaded('swp1')});
    context.currentPlan = {entries: [entry('swp2')], changes: {leaf1: {}}};
    await context.applyPlan(true);
    await context.applyPlan(false);
    assert.equal(context.appliedPlan.id, 'plan-1');
    assert.deepEqual(banner, BANNER);
    await context.applyPlan(false);
    assert.equal(context.appliedPlan.id, 'plan-2');
    assert.deepEqual(banner, {innerHTML: '', style: {display: 'none'}});
});

test('the banner of a loaded plan counts the devices the plan deploys', async () => {
    const {context, elements, steps} = page([
        {success: true, plan: {id: 'plan-1', name: 'move', created: 'now', total_applied: 1, changes: {
            leaf1: {applied: [{section: 'interfaces', name: 'swp3', old: 'A', new: 'B'}], skipped: []},
            leaf2: {applied: [], skipped: [skip('swp3')]}}}},
        {success: true, port_profiles: {B: {sw_port_mode: 'access', access_vlan: 20}}, vlan_profiles: {}},
    ]);
    await context.loadPlan('plan-1');
    assert.deepEqual(plain(context.planDevices()), ['leaf1']);
    const banner = elements['loaded-plan-banner'];
    assert.equal(banner.style.display, 'block');
    assert.match(banner.innerHTML, /\(1 changes on 1 device\(s\), created now\)/);
    assert.deepEqual(plain(context.portProfiles), {B: {sw_port_mode: 'access', access_vlan: 20}});
    assert.deepEqual(steps, [5]);
});

// ---- Job log of a deploy that failed with the bounce requested ----

test('the lines of a bounce that did not run are shown as errors', () => {
    const lines = [];
    const context = vm.createContext({termAppend: (id, text, cls) => lines.push([text, cls || ''])});
    vm.runInContext(fragment('    function stripAnsi(', '    async function ansibleApiCall('), context);
    context.termAppendAnsible('deploy-term',
        'ok: [leaf1]\n' +
        'Port bounce NOT run: the deploy ended with exit code 2.\n' +
        'NOT BOUNCED: leaf1 - deploy result is "applied" (the switch runs the new config); ports not bounced: swp1\n' +
        'NOT BOUNCED: leaf2 - no deploy result recorded for this run (unreachable or skipped); ports not bounced: bond7\n' +
        'Run Deploy again with the port bounce once the failure is fixed.');
    assert.deepEqual(lines.map(([text, cls]) => [text.split(/[:(]/)[0].trim(), cls]), [
        ['ok', 'ok'], ['Port bounce NOT run', 'err'], ['NOT BOUNCED', 'err'], ['NOT BOUNCED', 'err'],
        ['Run Deploy again with the port bounce once the failure is fixed.', '']]);
});
