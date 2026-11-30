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
async function diff(reply) {
    const lines = [], overlay = [];
    const context = vm.createContext({
        planDevices: () => ['leaf1'], clearTerm() {}, showLoading: on => overlay.push(!!on),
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

test('a locked inventory and a request error keep their single line', async () => {
    const locked = 'Another config edit, deploy, diff, or generate is already running. Try again shortly.';
    assert.deepEqual(await diff({success: false, locked: true, error: locked}), [[locked, 'err']]);
    assert.deepEqual(await diff(new TypeError('Failed to fetch')), [['Error: Failed to fetch', 'err']]);
});
