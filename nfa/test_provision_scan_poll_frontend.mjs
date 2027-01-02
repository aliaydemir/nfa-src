// Provision > Discovered: the scan runs on the server; a status request that
// hit a busy inventory lock or got no answer must not end the tracking.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/provision.html', import.meta.url), 'utf8');
const BUSY = { success: false, error_code: 'inventory_busy', error: 'Inventory lock is busy, please retry' };
const RUNNING = { success: true, job: { complete: false } };
const DONE = { success: true, job: { complete: true, status: 'success', result: { reachable: 3 } } };

function harness(replies) {
    const timers = [], toasts = [], applied = [], dialogs = [], scans = [];
    let resets = 0, asked = 0, open = 0;
    const context = {
        document: { getElementById: () => ({ classList: { contains: () => open-- > 0 } }) },
        apiCall: async () => { asked += 1; return replies.shift(); },
        setTimeout: callback => { timers.push(callback); return timers.length; },
        clearTimeout: () => {},
        resetDiscoveryButton: () => { resets += 1; },
        showToast: message => toasts.push(message),
        applyDiscoveryResult: result => applied.push(result),
        showConfirmModal: (...dialog) => dialogs.push(dialog),
        runSubnetScan: names => scans.push(names),
        escHtml: text => String(text).replace(/</g, '&lt;'),
        discoveryJobId: '', _scanInProgress: false, discoveryPollTimer: null,
    };
    const start = page.indexOf('const DISCOVERY_POLL_RETRIES');
    const end = page.indexOf('// Periodic background scan', start);
    assert.ok(start > 0 && end > start);
    vm.createContext(context);
    vm.runInContext(page.slice(start, end), context);
    const settle = () => new Promise(resolve => setImmediate(resolve));
    return {
        context, toasts, applied, dialogs, scans,
        get resets() { return resets; },
        get asked() { return asked; },
        otherDialogFor(seconds) { open = seconds; },
        async run() {
            context.trackDiscoveryJob('job', true);
            await settle();
            while (timers.length) { timers.shift()(); await settle(); }
        },
    };
}

test('a busy inventory lock is retried and the finished scan still lands', async () => {
    const h = harness([BUSY, BUSY, RUNNING, BUSY, DONE]);
    await h.run();
    assert.deepEqual(h.applied, [{ reachable: 3 }]);
    assert.deepEqual(h.toasts, []);
    assert.equal(h.context._scanInProgress, false);
});

test('a request that never got an answer is retried too', async () => {
    const h = harness([{ success: false, error: 'Failed to fetch' }, DONE]);
    await h.run();
    assert.equal(h.applied.length, 1);
});

test('an answer about the job itself is final', async () => {
    const h = harness([{ success: false, error: 'Discovery job not found' }, DONE]);
    await h.run();
    assert.equal(h.asked, 1);
    assert.deepEqual(h.applied, []);
    assert.match(h.toasts[0], /Scan status failed: Discovery job not found/);
    assert.equal(h.resets, 1);
});

test('the retries are bounded', async () => {
    const h = harness(Array.from({ length: 30 }, () => BUSY));
    await h.run();
    assert.equal(h.asked, 11);
    assert.match(h.toasts[0], /Scan status failed/);
    assert.equal(h.context._scanInProgress, false);
});

test('what a scan would change is asked with the names, and done for these names alone', async () => {
    const all = ['base_config', 'ztp_disable', 'hostname'];
    const found = [{ hostname: 'leaf-01', calls_itself: 'leaf-01', actions: ['base_config', 'ztp_disable'] },
        { hostname: 'leaf-07', calls_itself: '<cumulus', actions: all }];
    const h = harness([{ success: true, job: { complete: true, status: 'success', result: { would_change: found } } }]);
    await h.run();
    const [[title, text, apply, yes, no]] = h.dialogs;
    assert.equal(title, 'Change 2 switches?');
    assert.deepEqual([yes, no], ['Scan and apply', 'Scan only']);
    const lines = [...text.matchAll(/<strong>(.*?)<\/strong><br>(.*?)<\/span>/g)].map(([, what, names]) => [what, names]);
    assert.deepEqual(lines, [['Base Config (the shell files of NFA) on 2 switches', 'leaf-01, leaf-07'],
        ['ZTP switched off on 2 switches', 'the same'], ['Another hostname on 1 switch', '&lt;cumulus &rarr; leaf-07']]);
    assert.deepEqual(h.scans, []);
    assert.match(text, /For some of them alone: <strong>Scan only<\/strong>, then the tab <strong>Base Config<\/strong>/);
    apply();
    assert.deepEqual(JSON.parse(JSON.stringify(h.scans)), [['leaf-01', 'leaf-07']]);
});

test('the question of a scan does not take the place of another one that is open', async () => {
    const h = harness([{ success: true, job: { complete: true, status: 'success', result: { would_change: [{ hostname: 'leaf-01', actions: ['hostname'] }] } } }]);
    h.otherDialogFor(3);
    const waits = [];
    h.context.setTimeout = (callback, after) => { waits.push([after, h.dialogs.length]); callback(); };
    h.context.trackDiscoveryJob('job', true);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(waits.filter(([after]) => after === 1000), [[1000, 0], [1000, 0], [1000, 0]]);
    assert.equal(h.dialogs.length, 1);
});

test('a scan with nothing to change asks nothing, nor does one that somebody else started', async () => {
    const answer = { success: true, job: { complete: true, status: 'success', result: { would_change: [] } } };
    const h = harness([answer]);
    await h.run();
    assert.deepEqual([h.dialogs, h.applied.length], [[], 1]);
    const other = harness([{ success: true, job: { complete: true, status: 'success', result: { would_change: [{ hostname: 'leaf-01', actions: ['hostname'] }] } } }]);
    other.context.trackDiscoveryJob('job', false);
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual([other.dialogs, other.applied.length], [[], 1]);
});

test('a refresh that failed keeps the rows that are on screen', () => {
    const body = page.slice(page.indexOf('async function loadDiscoveryCache()'),
        page.indexOf('// Re-attach to a server-side job'));
    assert.match(body, /else if \(!data\.success && allDiscovered\.length > 0\) \{/);
});
