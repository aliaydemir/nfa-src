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
    const timers = [], toasts = [], applied = [];
    let resets = 0, asked = 0;
    const context = {
        document: { getElementById: () => ({}) },
        apiCall: async () => { asked += 1; return replies.shift(); },
        setTimeout: callback => { timers.push(callback); return timers.length; },
        clearTimeout: () => {},
        resetDiscoveryButton: () => { resets += 1; },
        showToast: message => toasts.push(message),
        applyDiscoveryResult: result => applied.push(result),
        escHtml: text => text,
        discoveryJobId: '', _scanInProgress: false, discoveryPollTimer: null,
    };
    const start = page.indexOf('const DISCOVERY_POLL_RETRIES');
    const end = page.indexOf('// Periodic background scan', start);
    assert.ok(start > 0 && end > start);
    vm.createContext(context);
    vm.runInContext(page.slice(start, end), context);
    const settle = () => new Promise(resolve => setImmediate(resolve));
    return {
        context, toasts, applied,
        get resets() { return resets; },
        get asked() { return asked; },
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

test('a refresh that failed keeps the rows that are on screen', () => {
    const body = page.slice(page.indexOf('async function loadDiscoveryCache()'),
        page.indexOf('// Re-attach to a server-side job'));
    assert.match(body, /else if \(!data\.success && allDiscovered\.length > 0\) \{/);
});
