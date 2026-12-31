import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-migration.html', import.meta.url), 'utf8');
function fragment(start, end) { return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))); }
const DRIFT = 'current profile is C, expected B';

// Runs applyPlan() / rollbackPlan() against queued migrate-port-profiles replies.
function page(replies, globals = {}) {
    const elements = {}, alerts = [], confirms = [], steps = [], posts = [];
    const context = vm.createContext({
        appliedPlan: null, currentPlan: null, portRows: [],
        // style: Apply and Rollback hide the "Loaded plan" banner
        $: id => elements[id] || (elements[id] = {innerHTML: '', value: 'move', disabled: true, checked: false, style: {}}),
        escapeHtml: value => String(value == null ? '' : value),
        fetch: async (url, options) => { posts.push(JSON.parse(options.body)); return {json: async () => replies.shift()}; },
        confirmAsync: async message => { confirms.push(message); return true; },
        showAlert: (message, title) => alerts.push({title, message}),
        showLoading() {}, goStepRefresh() {}, buildPreview() {}, goStep: n => steps.push(n),
        refreshStep1() {},  // the Step 1 redraw: test_ansible_r2_migration_plan_frontend.mjs
        ...globals,
    });
    vm.runInContext(fragment('    async function applyPlan(dryRun)', '    // ---------- Step 4: generate'), context);
    vm.runInContext(fragment('    function planDevices()', '    function buildDeployScope()'), context);
    vm.runInContext(fragment('    async function rollbackPlan()', '    // ---------- Saved plans'), context);
    return {context, elements, alerts, confirms, steps, posts};
}
const entry = (name, old = 'A', target = 'B') => ({device: 'leaf1', section: 'interfaces', name, old, new: target});
const applied = (...names) => ({id: 'plan-1', name: 'move', changes: {leaf1: {applied: names.map(name => ({section: 'interfaces', name, old: 'A', new: 'B'}))}}});
const skip = name => ({section: 'interfaces', name, reason: DRIFT});

test('an Apply that writes nothing keeps the plan of the session', async () => {
    const {context, elements} = page([
        {success: true, plan_id: 'plan-1', total_applied: 1, total_skipped: 1, results: {leaf1: {applied: 1, skipped: [skip('swp2')]}}},
        {success: true, plan_id: null, total_applied: 0, total_skipped: 1, results: {leaf1: {applied: 0, skipped: [skip('swp2')]}}},
    ]);
    context.currentPlan = {entries: [entry('swp1'), entry('swp2')], changes: {leaf1: {}}};
    await context.applyPlan(false);
    assert.equal(context.appliedPlan.id, 'plan-1');
    assert.equal(elements['to-step4-btn'].disabled, false);
    assert.equal(elements['rollback-btn'].disabled, false);
    assert.doesNotMatch(elements['apply-results'].innerHTML, /Nothing was written/);
    context.currentPlan = {entries: [entry('swp2')], changes: {leaf1: {}}};
    await context.applyPlan(false);
    assert.equal(context.appliedPlan.id, 'plan-1');
    assert.deepEqual(Array.from(context.planDevices()), ['leaf1']);
    assert.deepEqual(Array.from(context.appliedPlan.changes.leaf1.applied, e => e.name), ['swp1']);
    const box = elements['apply-results'].innerHTML;
    assert.match(box, /note-box warn/);
    assert.match(box, /Nothing was written to host_vars\./);
    assert.match(box, /The earlier plan <span class="mono">plan-1<\/span> stays active for Diff, Deploy and Rollback\./);
});

test('a first Apply that writes nothing leaves steps 4 and 5 closed', async () => {
    const {context, elements} = page([
        {success: true, plan_id: null, total_applied: 0, total_skipped: 1, results: {leaf1: {applied: 0, skipped: [skip('swp2')]}}},
    ]);
    context.currentPlan = {entries: [entry('swp2')], changes: {leaf1: {}}};
    await context.applyPlan(false);
    assert.equal(context.appliedPlan, null);
    assert.equal(elements['to-step4-btn']?.disabled ?? true, true);
    assert.equal(elements['rollback-btn']?.disabled ?? true, true);
    assert.match(elements['apply-results'].innerHTML, /Nothing was written to host_vars\./);
    assert.doesNotMatch(elements['apply-results'].innerHTML, /stays active/);
});

test('a dry run never claims that nothing was written', async () => {
    const {context, elements} = page([
        {success: true, dry_run: true, plan_id: null, total_applied: 0, total_skipped: 1, results: {leaf1: {applied: 0, skipped: [skip('swp2')]}}},
    ]);
    context.currentPlan = {entries: [entry('swp2')], changes: {leaf1: {}}};
    await context.applyPlan(true);
    assert.equal(context.appliedPlan, null);
    assert.doesNotMatch(elements['apply-results'].innerHTML, /Nothing was written/);
});

test('rollback names every port it could not revert', async () => {
    const {context, alerts, confirms, steps, posts} = page([
        {success: true, plan_id: 'plan-2', total_applied: 1, total_skipped: 2,
         results: {leaf1: {applied: 1, skipped: [skip('swp2'), skip('swp3')]}}},
    ], {appliedPlan: applied('swp1', 'swp2', 'swp3')});
    await context.rollbackPlan();
    assert.match(confirms[0], /^Revert 3 port-profile change\(s\)\?/);
    assert.deepEqual(posts[0].changes.leaf1.interfaces.swp1, {old: 'B', new: 'A'});
    assert.equal(alerts.length, 1);
    assert.equal(alerts[0].title, 'Rollback Partially Applied');
    assert.equal(alerts[0].message,
        'Rollback written for 1 of 3 port(s) (plan plan-2).\n\n' +
        '2 port(s) were NOT reverted:\n' +
        `leaf1 swp2: ${DRIFT}\nleaf1 swp3: ${DRIFT}\n\n` +
        'Now run Generate, Diff and Deploy in Step 4 to push the reverted ports to the switches.');
    assert.equal(context.appliedPlan.id, 'plan-2');
    assert.deepEqual(Array.from(context.appliedPlan.changes.leaf1.applied, e => e.name), ['swp1']);
    assert.deepEqual(steps, [4]);
});

test('rollback that reverts nothing keeps the plan and stays on the step', async () => {
    const {context, alerts, steps} = page([
        {success: true, plan_id: null, total_applied: 0, total_skipped: 2,
         results: {leaf1: {applied: 0, skipped: [skip('swp1'), skip('swp2')]}}},
    ], {appliedPlan: applied('swp1', 'swp2')});
    await context.rollbackPlan();
    assert.equal(alerts.length, 1);
    assert.equal(alerts[0].title, 'Rollback Not Applied');
    assert.equal(alerts[0].message,
        'Nothing was reverted: none of the 2 port(s) could be rolled back, host_vars is unchanged.\n\n' +
        `leaf1 swp1: ${DRIFT}\nleaf1 swp2: ${DRIFT}\n\nThe plan stays loaded.`);
    assert.equal(context.appliedPlan.id, 'plan-1');
    assert.deepEqual(Array.from(context.appliedPlan.changes.leaf1.applied, e => e.name), ['swp1', 'swp2']);
    assert.deepEqual(steps, []);
});

test('rollback reports a device whose host_vars could not be edited once', async () => {
    const plan = applied('swp1');
    plan.changes.leaf2 = {applied: [{section: 'interfaces', name: 'swp7', old: 'A', new: 'B'}, {section: 'bonds', name: 'bond1', old: 'A', new: 'B'}]};
    const {context, alerts} = page([
        {success: true, plan_id: 'plan-2', total_applied: 1, total_skipped: 2, results: {
            leaf1: {applied: 1, skipped: []},
            leaf2: {applied: 0, error: 'Cannot parse host_vars: while parsing a flow mapping\n  in "/x/leaf2.yaml", line 1', skipped: [
                {section: 'interfaces', name: 'swp7', reason: 'host_vars could not be parsed'},
                {section: 'bonds', name: 'bond1', reason: 'host_vars could not be parsed'}]}}},
    ], {appliedPlan: plan});
    await context.rollbackPlan();
    assert.equal(alerts[0].title, 'Rollback Partially Applied');
    assert.equal(alerts[0].message,
        'Rollback written for 1 of 3 port(s) (plan plan-2).\n\n2 port(s) were NOT reverted:\n' +
        'leaf2: Cannot parse host_vars: while parsing a flow mapping\n\n' +
        'Now run Generate, Diff and Deploy in Step 4 to push the reverted ports to the switches.');
    assert.deepEqual(Array.from(context.planDevices()), ['leaf1']);
});

test('each rollback says where it leads, however often it is taken back', async () => {
    // Applied, rolled back, and the migration wanted after all: the third question said "brings the migration BACK", and took it off
    const done = id => ({ success: true, plan_id: id, total_applied: 1, total_skipped: 0, results: { leaf1: { applied: 1, skipped: [] } } });
    const { context, confirms, posts } = page(['2', '3', '4'].map(done), { appliedPlan: { ...applied('swp1'), name: 'r'.repeat(60) } });
    for (let i = 0; i < 3; i++) await context.rollbackPlan();
    assert.deepEqual(confirms.map(text => /brings the migration BACK/.test(text)), [false, true, false]);
    const name = 'r'.repeat(55);        // the server keeps 64 characters: without "-rollback" the plan passed for a migration
    assert.deepEqual(posts.map(post => post.plan_name), [name + '-rollback', name + '-again', (name + '-again').slice(0, 55) + '-rollback']);
});

test('a complete rollback keeps its message', async () => {
    const {context, alerts, steps} = page([
        {success: true, plan_id: 'plan-2', total_applied: 2, total_skipped: 0, results: {leaf1: {applied: 2, skipped: []}}},
    ], {appliedPlan: applied('swp1', 'swp2')});
    await context.rollbackPlan();
    assert.deepEqual(alerts, [{title: 'Rollback Applied', message:
        'Rollback written (2 changes, plan plan-2).\n\nNow run Generate, Diff and Deploy in Step 4 to push it to the switches.'}]);
    assert.equal(context.appliedPlan.id, 'plan-2');
    assert.deepEqual(steps, [4]);
});

function deployConfirm(bounce, state = {}, titles = []) {
    const confirms = [];
    const context = vm.createContext({
        fetch: async (url, options) => {
            assert.deepEqual([url, options.method, options.body], ['/edit-config?action=validate&state=only', 'POST', 'devices=leaf1%2Cleaf2']);
            return {json: async () => state};
        },
        appliedPlan: {id: 'plan-1', changes: {
            leaf1: {applied: [{section: 'interfaces', name: 'swp1'}, {section: 'interfaces', name: 'swp2'}, {section: 'bonds', name: 'bond1'}]},
            leaf2: {applied: [{section: 'interfaces', name: 'swp1'}]},
            leaf3: {applied: []}}},
        $: () => ({checked: bounce}), planDevices: () => ['leaf1', 'leaf2'],
        confirmAsync: async (message, title) => { confirms.push(message); titles.push(title); return false; },
        clearTerm() {}, termAppend() {}, showLoading() {},
        ansibleApiCall: async () => { throw new Error('deploy must not start'); },
    });
    vm.runInContext(fragment('    // Deploy sends what Generate has written', '    // ---------- Step 5:'), context);
    return context.runDeploy().then(() => confirms);
}
const DEPLOY = 'Deploy to 2 device(s)?\n\nleaf1\nleaf2\n\nThis will apply the new access VLANs on live switches!';

test('deploy confirmation without bounce is unchanged', async () => {
    assert.deepEqual(await deployConfirm(false), [DEPLOY]);
});

test('deploy confirmation names files that Generate has not written since the plan', async () => {
    // A rollback was deployed without Generate: the old file went out, and the switches kept the plan.
    for (const [state, names] of [[{generate_state: {stale_devices: ['leaf2'], missing_devices: ['leaf1']}}, '2 device(s) are older than the variables or templates, or not there: leaf2, leaf1'],
        [{success: false, needs_generate: true}, '2 device(s) are older than the variables or templates, or not there: leaf1, leaf2']]) {
        const titles = [];
        assert.deepEqual(await deployConfirm(false, state, titles), [`The generated files of ${names}. This plan is not in them. Run Generate first.\n\n` + DEPLOY]);
        assert.deepEqual(titles, ['Deploy Old Files?']);
    }
});

test('deploy confirmation names the bounce and its port count', async () => {
    assert.deepEqual(await deployConfirm(true), [DEPLOY +
        '\n\nPort bounce is ON: after a successful deploy, 4 migrated port(s) on these device(s) are taken down (ifdown), ' +
        'held for 7 s and brought back up (ifup). Endpoints on those ports lose link during the bounce.']);
});

test('switches the deploy skipped are shown as errors and the job ends as failed', async () => {
    const lines = [];
    const context = vm.createContext({
        termAppend: (id, text, cls) => lines.push([text, cls || '']),
        fetch: async () => ({status: 200, json: async () => ({success: false, done: true, exit_code: 3, output:
            'ok: [leaf1]\nNOT DEPLOYED: leaf2 - no deploy result recorded for this run (unreachable or skipped); ports not bounced: swp7\n' +
            'Deploy incomplete: the switches listed as NOT DEPLOYED above did not get the new config and their ports were not bounced. Run Deploy again once they are reachable.\n' +
            'Cannot tell which switches were deployed; no port was bounced: Invalid deploy start time'})}),
        localStorage: {removeItem() {}}, DEPLOY_JOB_KEY: 'job', DEPLOY_POLL_MAX_ERRORS: 3, DEPLOY_POLL_INTERVAL: 1,
        showLoading() {}, sleep: async () => {}, encodeURIComponent,
    });
    vm.runInContext(fragment('    function stripAnsi(', '    async function ansibleApiCall('), context);
    vm.runInContext(fragment('    function showDeployCompletion(', '    function resumeDeployJob('), context);
    await context.pollDeployStatus('job-1', ['leaf1', 'leaf2']);
    const cls = Object.fromEntries(lines.map(([text, c]) => [text.split(/[:(;]/)[0].trim(), c]));
    assert.equal(cls['ok'], 'ok');
    assert.equal(cls['NOT DEPLOYED'], 'err');
    assert.equal(cls['Deploy incomplete'], 'err');
    assert.equal(cls['Cannot tell which switches were deployed'], 'err');
    assert.deepEqual(lines.at(-1), ['Deploy of leaf1, leaf2: finished (exit code 3).', 'err']);
    // Another plan may be open by then, and a device may have left the inventory: "Deployed 1/1" in green
    for (const [devs, line] of [[['leaf1'], ['Deploy of leaf1: Deployed 1/1. Failed 0. Unreachable 0.', 'ok']],
        [['leaf1', 'leaf9'], ['Deploy of leaf1, leaf9: Deployed 1/1. Failed 0. Unreachable 0. No result for 1 device(s): the playbook does not cover them.', 'warn']]]) {
        context.showDeployCompletion({success: true, exit_code: 0, output: '║ DEPLOY SUMMARY: ║\nTOTAL: 1\n✓ Deployed: 1\nPLAY RECAP ***\nleaf1 : ok=3 failed=0 unreachable=0'}, devs);
        assert.deepEqual(lines.at(-1), line);
    }
});

test('the question of a rollback says what it writes', async () => {
    // Pressed once more after a rollback it asked the same, and brought the migration back
    for (const [name, own] of [['move', false], ['move-rollback', true]]) {
        const {context, confirms} = page([]);
        const names = Array.from({length: 13}, (_, n) => 'swp' + (n + 1));
        context.confirmAsync = async message => { confirms.push(message); return false; };
        context.appliedPlan = {...applied(...names), name};
        await context.rollbackPlan();
        assert.equal(confirms.length, 1);
        assert.equal(confirms[0].startsWith('This plan is a rollback itself: reverting it brings the migration BACK.'), own);
        assert.ok(confirms[0].includes('Revert 13 port-profile change(s)?\n\nleaf1 swp1: B -> A\n'), confirms[0]);
        assert.ok(confirms[0].includes('\n... and 1 more'));
    }
});
