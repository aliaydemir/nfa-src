// Fabric Migration, Step 4: a Diff that failed ends with an error line that
// carries the backend's reason; a successful Diff adds no line of its own.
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

// Terminal lines of one runDiff() after its "=== DIFF: ... ===" header, as [text, class]
async function diff(reply, old = [], diffedFiles = {}) {
    const lines = [], overlay = [];
    const context = vm.createContext({
        planDevices: () => ['leaf1'], devicesWithOldFiles: async () => old, jobResult: async reply => reply, clearTerm() {}, showLoading: on => overlay.push(!!on),
        generatedNow: { leaf1: 'aa' }, diffedFiles, stripAnsi: String,
        termAppend: (id, text, cls) => lines.push([text, cls || '']),
        termAppendAnsible: (id, text) => { for (const line of text.split('\n')) lines.push([line, '']); },
        ansibleApiCall: async (action, hosts) => {
            assert.deepEqual([action, hosts], ['diff', 'leaf1']);
            if (reply instanceof Error) throw reply;
            return reply;
        },
    });
    vm.runInContext(fragment('    async function runDiff()', '    async function pollDeployStatus('), context);
    await context.runDiff();
    assert.deepEqual(lines.shift(), ['=== DIFF: leaf1 ===', 'hdr']);
    assert.deepEqual(overlay, [true, false]);
    return lines;
}

test('a failed Diff ends with the exit code after the playbook output', async () => {
    assert.deepEqual(await diff({success: false, output: 'PLAY [x] ***\nok: [leaf1]', error: 'Diff failed with exit code 2'}),
        [['PLAY [x] ***', ''], ['ok: [leaf1]', ''], ['Diff failed with exit code 2', 'err']]);
});

test('a failed Diff without playbook output is not an empty terminal', async () => {
    // The backend sends "\n" when the playbook printed nothing
    const lines = await diff({success: false, output: '\n', error: 'Diff failed with exit code 137'});
    assert.deepEqual(lines.at(-1), ['Diff failed with exit code 137', 'err']);
    assert.deepEqual(lines.filter(([text]) => text), [['Diff failed with exit code 137', 'err']]);
});

test('a refusal without output is shown once, as an error', async () => {
    assert.deepEqual(await diff({success: false, error: 'No host specified'}), [['No host specified', 'err']]);
});

test('a failure without a reason still says that the Diff failed', async () => {
    assert.deepEqual(await diff({success: false, output: 'x'}), [['x', ''], ['Diff failed.', 'err']]);
});

test('a successful Diff shows the playbook output only', async () => {
    assert.deepEqual(await diff({success: true, output: 'PLAY [x] ***\nok: [leaf1]'}),
        [['PLAY [x] ***', ''], ['ok: [leaf1]', '']]);
});

test('a Diff that has worked notes which file it has shown', async () => {
    for (const [reply, noted] of [[{ success: true, output: 'x' }, { leaf1: 'aa' }], [{ success: false, output: 'x' }, {}]]) {
        const files = {};
        await diff(reply, [], files);
        assert.deepEqual({ ...files }, noted);
    }
});

test('a Diff of files that do not have this plan yet says so', async () => {
    // Apply, then Diff without Generate: "No changes: 2", and the switches ran the old VLAN
    const lines = await diff({ success: true, output: 'ok: [leaf1]' }, ['leaf1']);
    assert.deepEqual(lines.at(-1), ['The generated files of 1 device(s) are older than the variables or templates, or not there: leaf1. ' +
        'This plan is not in them. Run Generate first.', 'err']);
});

test('Generate and Diff wait for the end of their job', async () => {
    // nginx ends a request after 300 seconds, a Generate for hundreds of switches takes longer
    const asked = [], answers = [{ json: { success: true, running: true, done: false } }, new Error('network'), { json: { success: true, done: true, output: 'x' } }];
    const context = vm.createContext({ encodeURIComponent, sleep: async () => {}, DEPLOY_POLL_INTERVAL: 1, DEPLOY_POLL_MAX_ERRORS: 2,
        fetch: async url => { asked.push(url); const answer = answers.shift(); if (answer instanceof Error) throw answer; return { status: answer.status || 200, json: async () => answer.json }; } });
    vm.runInContext(fragment('    async function jobResult(started)', '    async function runGenerate()'), context);
    assert.equal((await context.jobResult({ success: true, started: true, job_id: 'j 1' })).output, 'x');
    assert.deepEqual(asked, Array(3).fill('/ansible-api?action=deploy-status&job=j%201'));
    const locked = { success: false, locked: true };
    assert.equal(await context.jobResult(locked), locked);
    answers.push({ status: 401 });
    assert.match((await context.jobResult({ started: true, job_id: 'j' })).error, /^Session expired/);
    answers.push(new Error('a'), new Error('b'));
    assert.match((await context.jobResult({ started: true, job_id: 'j' })).error, /The job keeps running\.$/);
    assert.match(fragment('    async function ansibleApiCall(', '    // Generate and Diff run'), /if \(action !== 'deploy'\) params\.append\('async', '1'\);/);
});

test('a locked inventory and a request error keep their single line', async () => {
    const locked = 'Another config edit, deploy, diff, or generate is already running. Try again shortly.';
    assert.deepEqual(await diff({success: false, locked: true, error: locked}), [[locked, 'err']]);
    assert.deepEqual(await diff(new TypeError('Failed to fetch')), [['Error: Failed to fetch', 'err']]);
});
