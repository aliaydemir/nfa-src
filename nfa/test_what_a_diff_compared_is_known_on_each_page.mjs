// "Generated again since your Diff" was known to the page of the Diff alone. Who looked at the Diff on
// Fabric Config and pressed Deploy on Fabric Deploy, or F5 in between, sent the unfinished port of a
// colleague who had pressed Generate meanwhile, and was told nothing.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');
const cut = (page, from, to) => { const at = page.indexOf(from); assert.ok(at > 0, from); return page.slice(at, page.indexOf(to, at)); };
const storage = kept => ({ kept, getItem: key => kept[key] ?? null, setItem(key, value) { kept[key] = String(value); } });
const known = context => JSON.parse(vm.runInContext('JSON.stringify(diffedFiles)', context));

// What each page does when it is loaded, up to the first function behind it
const LOAD = {
    'fabric-config.html': ['        const generatedNow = {}, diffedFiles = {};', '        async function readOldFileNote('],
    'fabric-deploy.html': ['        const diffedFiles = {};', '        function noteDiffed('],
    'fabric-migration.html': ['    let generatedNow = {};', '    async function devicesWithOldFiles('],
};
const load = (name, kept) => {
    const context = vm.createContext({ sessionStorage: storage(kept) });
    vm.runInContext(cut(read(name), ...LOAD[name]), context);
    return context;
};

for (const name of Object.keys(LOAD)) {
    test(`${name} knows what was compared before it was loaded`, () => {
        assert.deepEqual(known(load(name, { fabricDeploy_diffed: '{"leaf1":"aa"}' })), { leaf1: 'aa' });
        for (const kept of [{}, { fabricDeploy_diffed: 'no JSON' }]) assert.deepEqual(known(load(name, kept)), {});
    });
}

test('a Diff on Fabric Config is known to the next page', async () => {
    const kept = { fabricDeploy_diffed: '{"leaf2":"bb"}' }, context = load('fabric-config.html', kept);
    let answer = { success: true, output: '' }, outcome = { uncheckedCount: 0 };
    Object.assign(context, { parseDiffOutcome: () => outcome, getTargetHost: () => 'leaf1', showLoading() {}, setStatus() {}, showOutputModal() {}, showDiffResult() {}, ansibleApiCall: async () => answer,
        readOldFileNote: async () => vm.runInContext("generatedNow.leaf1 = generatedNow.leaf1 ? 'cc' : 'aa'", context) });
    vm.runInContext(cut(read('fabric-config.html'), '        async function runDiff()', '        // Git Reset for selected device'), context);
    await context.runDiff();
    assert.deepEqual(known(load('fabric-deploy.html', kept)), { leaf2: 'bb', leaf1: 'aa' });
    // Nothing was compared: a run that failed, and one that ends in "Not Checked"
    for ([answer, outcome] of [[{ success: false, error: 'the switch did not answer' }, null], [{ success: true, output: '' }, { uncheckedCount: 1 }]]) {
        await context.runDiff();
        assert.deepEqual(known(load('fabric-migration.html', kept)), { leaf2: 'bb', leaf1: 'aa' });
    }
});

test('a Diff on Fabric Migration is known to the next page', async () => {
    const kept = {}, context = load('fabric-migration.html', kept);
    let output = '';
    Object.assign(context, { stripAnsi: text => String(text).replace(/\x1b\[[0-9;]*m/g, ''), planDevices: () => ['leaf1'], jobResult: async reply => reply, clearTerm() {}, showLoading() {}, termAppend() {}, termAppendAnsible() {},
        devicesWithOldFiles: async () => { vm.runInContext("generatedNow = { leaf1: 'aa' }", context); return []; }, ansibleApiCall: async () => ({ success: true, output }) });
    vm.runInContext(cut(read('fabric-migration.html'), '    async function runDiff()', '    async function pollDeployStatus('), context);
    // Two forms of "it did not answer"
    for (output of ['  ⚠ Unreachable: 1 switches\n║ UNREACHABLE SWITCHES: ║\n\x1b[0;32m⚠ leaf1\x1b[0m\n', 'PLAY RECAP ***\nleaf1   : ok=1 changed=0 unreachable=1 failed=0\n']) {
        await context.runDiff();
        assert.deepEqual(known(load('fabric-config.html', kept)), {});
    }
    output = '  ⚠ Unreachable: 1 switches\n⚠ leaf10\nPLAY RECAP ***\nleaf1   : ok=4 changed=0 unreachable=0 failed=0\n';
    await context.runDiff();
    assert.deepEqual(known(load('fabric-config.html', kept)), { leaf1: 'aa' });
});
