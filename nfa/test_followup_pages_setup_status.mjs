// Setup page status lines for two replies that are a success with a caveat.
//
// Setup → Run NFA on an inventory without devices: bin/nfa prints one line
// and exits 0 before it collects anything. The page reported "Done ✓ — Fabric /
// LLDP / Analysis pages are now up to date." above a log saying that nothing
// was collected. Setup → Backup & Restore: the export leaves a devices.yaml
// without devices out of the bundle and says so under "warnings", which the
// page did not show. The real page code is run in node:vm.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const setup = read('html/setup.html');
const flush = async () => { for (let i = 0; i < 10; i++) await new Promise(resolve => setImmediate(resolve)); };

function fragment(start, end) {
    const from = setup.indexOf(start);
    assert.notEqual(from, -1, 'not found: ' + start);
    const to = setup.indexOf(end, from);
    assert.notEqual(to, -1, 'not found: ' + end);
    return setup.slice(from, to);
}

// The page with the given reply per API action; records every status line.
function setupPage(replies) {
    const status = [], done = [], elements = {}, requests = [];
    const element = id => elements[id] ||= { textContent: '', disabled: false, checked: false,
        scrollHeight: 0, scrollTop: 0, clientHeight: 0, click() {}, remove() {} };
    const context = vm.createContext({
        setTimeout: () => 0, clearTimeout() {}, atob, Uint8Array, Blob,
        URL: { createObjectURL: () => 'blob:bundle', revokeObjectURL() {} },
        fetch: async (url, options) => {
            requests.push(JSON.parse(options.body));
            const reply = replies[requests.at(-1).action];
            assert.ok(reply, 'unexpected request: ' + options.body);
            return { json: async () => reply };
        },
        document: { getElementById: element, createElement: () => element('download-link'),
            body: { appendChild() {} } },
        setStatus: (id, message, cls) => status.push({ id, message, cls }),
        markDone: (step, isDone) => done.push([step, isDone]),
    });
    vm.runInContext('let runActive = false, runPollTimer = null, runJobId = null, runPollEpoch = 0;', context);
    vm.runInContext(fragment('/* ---- Step 8: Run NFA', '/* ---- Step 11: Update NFA'), context);
    vm.runInContext(fragment('async function backupExport(){', 'async function backupImport(){'), context);
    return { context, status, done, element, requests };
}

// What bin/nfa prints for an inventory without devices, in the image's tree.
const nothingCollected = (() => {
    const line = read('bin/nfa').match(/^    echo "(No devices in \$NFA_DIR\/devices\.yaml yet, [^"]*)"$/m);
    assert.ok(line, 'the no-devices line of bin/nfa was not found');
    return line[1].replace('$NFA_DIR', '/home/nfa/nfa');
})();
const job = 'a'.repeat(32);
const finished = (log, exitCode) => ({ success: true, done: true, ok: exitCode === 0, running: false,
    pid_recorded: false, job_id: job, stale_reservation: false, exit_code: exitCode, log });

// Run NFA clicked, then the page reopened on the same finished run.
async function runThenReopen(reply) {
    const page = setupPage({ run: { success: true, job_id: job }, 'run-log': reply });
    await page.context.runNFA();
    await flush();
    const clicked = { ...page.status.at(-1), done: page.done.at(-1), log: page.element('run-output').textContent };
    await page.context.showRunLog();
    await flush();
    return { clicked, reopened: { ...page.status.at(-1), done: page.done.at(-1) } };
}

test('Run NFA on an inventory without devices does not report refreshed pages', async () => {
    const { clicked, reopened } = await runThenReopen(finished(nothingCollected, 0));
    assert.equal(clicked.log, nothingCollected);
    for (const shown of [clicked, reopened]) {
        assert.equal(shown.id, 'run-status');
        assert.notEqual(shown.cls, 'ok');
        assert.notEqual(shown.cls, 'err');
        assert.match(shown.message, /no devices/);
        assert.doesNotMatch(shown.message, /up to date|successfully|✓/);
        assert.deepEqual(shown.done, ['run', false]);
    }
});

test('Run NFA that collected, or failed, reports what it did before', async () => {
    const collected = await runThenReopen(finished('Asset discovery...\nNo devices in maintenance.\nDone', 0));
    assert.deepEqual(collected.clicked, { id: 'run-status', cls: 'ok', done: ['run', true],
        message: 'Done ✓ — Fabric / LLDP / Analysis pages are now up to date.',
        log: 'Asset discovery...\nNo devices in maintenance.\nDone' });
    assert.deepEqual(collected.reopened, { id: 'run-status', cls: 'info', done: ['run', true],
        message: 'Last run finished successfully.' });

    const failed = await runThenReopen(finished('Asset discovery failed; monitoring was not published.', 1));
    assert.deepEqual([failed.clicked.message, failed.clicked.cls, failed.clicked.done],
        ['NFA run failed (exit 1) — review the log above.', 'err', ['run', false]]);
    assert.deepEqual([failed.reopened.message, failed.reopened.cls, failed.reopened.done],
        ['Last run failed (exit 1).', 'err', ['run', false]]);
});

test('a run that was killed before its first line frees the button in every page that follows it', async () => {
    // The first page that asks clears the PID away; a second one has the job alone to go by.
    for (const pid_recorded of [true, false]) {
        const page = setupPage({ run: { success: true, job_id: job }, 'run-log': { ...finished('', null), done: false, pid_recorded } });
        await page.context.runNFA();
        await flush();
        assert.match(page.status.at(-1).message, /^NFA run was interrupted/);
        assert.equal(page.element('run-btn').disabled, false);
    }
    const starting = setupPage({ run: { success: true, job_id: job },
        'run-log': { ...finished('', null), done: false, running: true } });
    await starting.context.runNFA();
    await flush();
    assert.doesNotMatch(starting.status.at(-1).message, /interrupted/);
    assert.equal(starting.element('run-btn').disabled, true);
});

const leftOut = 'devices.yaml was left out of the bundle: it has no devices.';

test('Backup export shows what the export left out of the bundle', async () => {
    // The sentence the export handler puts under "warnings"
    assert.ok(read('html/setup-api.sh').includes(`'devices.yaml was left out of the bundle: it has no devices.'`));
    const page = setupPage({ 'backup-export': { success: true, filename: 'nfa-config.tar.gz', data: '',
        has_key: false, files: ['tracking.yaml'], warnings: [leftOut] } });
    await page.context.backupExport();
    const shown = page.status.at(-1);
    assert.deepEqual([shown.id, shown.cls], ['bk-export-msg', 'ok']);
    assert.ok(shown.message.startsWith('Downloaded bundle — store it securely ✓'), shown.message);
    assert.ok(shown.message.includes(leftOut), shown.message);
});

test('Backup export without warnings shows the line it always did', async () => {
    // "warnings" is empty for a complete bundle and absent in a 4.2.x reply
    for (const [extra, message] of [
        [{ has_key: false, warnings: [] }, 'Downloaded bundle — store it securely ✓'],
        [{ has_key: false }, 'Downloaded bundle — store it securely ✓'],
        [{ has_key: true, warnings: [] },
            'Downloaded bundle — store it securely; it includes the collector private key ✓'],
    ]) {
        const page = setupPage({ 'backup-export': { success: true, filename: 'nfa-config.tar.gz', data: '',
            files: ['devices.yaml'], ...extra } });
        await page.context.backupExport();
        assert.deepEqual(page.status.at(-1), { id: 'bk-export-msg', message, cls: 'ok' });
    }
});

test('a restore cannot be started a second time while it runs', async () => {
    // The second one found nothing to change, and its answer took the place of "Cable Check is on now".
    const { context, status, element } = setupPage({ 'backup-import': { success: true, restored: ['devices.yaml'], changed: ['CABLE_CHECK'], cable_check: true },
        'backup-inspect': { success: true, files: ['devices.yaml'], devices: 3 } });
    Object.assign(context, { hasUnsavedSetupChanges: () => false, invalidateSetupCachesAfterRestore() {}, window: { confirm: () => true },
        FileReader: class { readAsDataURL(file) { this.result = 'data:;base64,eA=='; setImmediate(() => file.broken ? this.onerror(new Error('gone')) : this.onload()); } } });
    vm.runInContext(fragment('// What a restore of this backup replaces', 'function invalidateSetupCachesAfterRestore(){'), context);
    const file = element('bk-file'), button = element('bk-import-btn');
    for (const [chosen, said] of [[{}, /Cable Check is on now/], [{ broken: true }, /Could not read file/]]) {
        file.files = [chosen];
        const restoring = context.backupImport();
        assert.equal(button.disabled, true);
        await restoring;
        assert.equal(button.disabled, false);
        assert.match(status.at(-1).message, said);
    }
});

test('nothing is replaced before the answer to the question what will be', async () => {
    const found = { success: true, files: ['devices.yaml', 'notifications.yaml', 'topology.dot'], devices: 1, devices_now: 55, key: true,
        settings: { NFA_CRON: '*/5 * * * *', SKIP_L1: 'true', PUBLIC_EXPORTS: 'true', CABLE_CHECK: 'false' }, clears: ['AI_API_KEY'] };
    const asked = [], replies = { 'backup-inspect': found, 'backup-import': { success: true, restored: ['devices.yaml'], kept: { name: 'nfa-before-restore-20261230-180000.tar.gz' } } };
    const { context, status, element, requests } = setupPage(replies);
    let answer = false;
    Object.assign(context, { hasUnsavedSetupChanges: () => true, invalidateSetupCachesAfterRestore() {}, window: { confirm: text => { asked.push(text); return answer; } },
        FileReader: class { readAsDataURL() { this.result = 'data:;base64,eA=='; setImmediate(() => this.onload()); } } });
    vm.runInContext(fragment('// What a restore of this backup replaces', 'function invalidateSetupCachesAfterRestore(){'), context);
    element('bk-file').files = [{}];
    await context.backupImport();
    assert.equal(asked[0], 'The restore replaces at once:\n\n• devices.yaml: 1 device in the backup, 55 on this server\n• notifications.yaml\n• topology.dot\n'
        + '• the SSH key with which NFA signs in to the switches\n• Cable Check: it is switched off\n• the exports: they answer without a session then\n'
        + '• 2 settings with another value: schedule of the collection, SKIP_L1\n'
        + '• the API key of Ask-AI: it is removed, because the backup names another endpoint. The copy has no such key\n\n'
        + 'What is here now is kept on the server. Unsaved changes in the editors of Setup are lost. Continue?');
    assert.equal(status.at(-1).message, 'Nothing was changed.');
    assert.deepEqual(requests.map(request => request.action), ['backup-inspect']);
    answer = true;
    await context.backupImport();
    assert.match(status.at(-1).message, /What was here before is kept as ~\/nfa-before-restore-20261230-180000\.tar\.gz on the server\. To go back, fetch that file and restore it here\.$/);
    // The copy that was promised cannot be written: nothing has changed yet, and it is asked again
    replies['backup-import'] = { success: false, no_copy: 'disk full', error: 'x' };
    let answers = [true, false];
    context.window.confirm = text => { asked.push(text); return answers.shift(); };
    element('bk-file').files = [{}];
    await context.backupImport();
    assert.match(asked.pop(), /^What is here now cannot be kept: disk full\.\n\nRestore without a copy\? There is no way back then\.$/);
    assert.equal(status.at(-1).message, 'Nothing was changed.');
    answers = [true, true];
    await context.backupImport();
    assert.deepEqual(requests.slice(-2).map(request => request.without_copy), [undefined, true]);
    asked.splice(1);
    asked.push('');
    context.window.confirm = text => { asked.push(text); return true; };
    // A backup that cannot be read is refused before the question
    replies['backup-inspect'] = { success: false, error: 'Backup restore failed: not a gzip file' };
    element('bk-file').files = [{}];
    await context.backupImport();
    assert.deepEqual([asked.length, status.at(-1).message], [2, 'Backup restore failed: not a gzip file']);
    assert.match(context.restoreQuestion({ files: [], settings: {}, designs: ['P2P cabling'], designs_only: true }, false), /designs of the Inventory only\. They are added as new versions\. Continue\?$/);
    // Where none of its kind is in use, a design is put in use: nobody had been asked
    const LINE = '• the P2P cabling: none is in use here, so it is put in use';
    assert.equal(context.restoreQuestion({ files: [], settings: {}, designs: ['P2P cabling'], designs_new: ['P2P cabling'], designs_only: true }, false),
        `The backup has designs of the Inventory only. They are added as new versions.\n\n${LINE}\n\nContinue?`);
    assert.equal(context.restoreQuestion({ files: ['topology.dot'], settings: {}, designs: ['P2P cabling', 'IP allocation'], designs_new: ['P2P cabling'] }, false),
        `The restore replaces at once:\n\n• topology.dot\n${LINE}\n\nWhat is here now is kept on the server. Continue?`);
    assert.match(context.restoreQuestion({ files: [], settings: {}, designs: ['P2P cabling'], designs_new: [] }, false), /nothing that is different here, beside designs that are added as versions\. Restore/);
    assert.equal(context.restoreQuestion({ files: [], settings: {} }, false), 'The backup has nothing that is different here. Restore it all the same?');
    assert.match(context.restoreNotes({ kept: { error: 'disk full' } }), /There is no copy of what was here before: disk full\.$/);
    assert.match(context.restoreNotes({ kept: { name: 'x.tar.gz', folder: '/home/nfa/nfa/config', new: ['bmc.yaml'],
        lacking: ['devices.yaml cannot be read (line 1) and is in it as unreadable/devices.yaml.'] } }), new RegExp('kept as /home/nfa/nfa/config/x\\.tar\\.gz on the server.*'
        + 'What that copy does not bring back: devices\\.yaml cannot be read \\(line 1\\) and is in it as unreadable/devices\\.yaml\\. bmc\\.yaml was not here before and stays\\.$'));
});

test('a restore says what it changed beside the files, Cable Check first', () => {
    const { context } = setupPage({});
    vm.runInContext(fragment('// What a restore did beside the files', 'async function backupImport(){'), context);
    assert.equal(context.restoreNotes({ success: true, restored: ['devices.yaml'] }), '');
    const all = context.restoreNotes({ changed: ['NFA_CRON', 'SKIP_L1', 'CABLE_CHECK'], cable_check: true, no_cron_line: ['get-conf'], cleared_keys: ['AI_API_KEY'],
        set_aside: ['id_ed25519.before-restore', 'id_ed25519.before-restore.pub', 'id_rsa.before-restore'] });
    assert.match(all, /^ Cable Check is on now: the login page offers it without a password\. Settings with another value than before: schedule of the collection, SKIP_L1\. cron has no line for get-conf that Setup can change/);
    assert.match(all, /API key saved on this server was cleared.*kept as ~\/\.ssh\/id_ed25519\.before-restore and ~\/\.ssh\/id_rsa\.before-restore\.$/);
    assert.equal(context.restoreNotes({ changed: ['CABLE_CHECK'], cable_check: false }), ' Cable Check is off now.');
    // A backup of before the exports were closed opens them again.
    assert.equal(context.restoreNotes({ changed: ['PUBLIC_EXPORTS'], public_exports: true }), ' The exports answer without a sign-in now.');
    assert.equal(context.restoreNotes({ changed: ['PUBLIC_EXPORTS'], public_exports: false }), ' The exports need a session now.');
    assert.match(context.restoreNotes({ changed: [...'ABCDEFGHIJ'] }), /A, B, C, D, E, F, G, H and 2 more\.$/);
});
