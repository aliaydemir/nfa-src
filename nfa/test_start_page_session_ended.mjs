// A start page that is left open leads to the login page when its session has
// ended. It showed the last numbers for two minutes and then N/A beside the time
// of the last report, never said why, and went on asking every five seconds.
// It said nothing either when the server did not answer: every card went to N/A
// and the open issues to 15, as if the fabric were gone.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/start.html', import.meta.url), 'utf8');
const slice = (from, to) => page.slice(page.indexOf(from), page.indexOf(to, page.indexOf(from)));
const reader = slice('async function fetchPipelineFile(', 'function parsePipelineMarker(') +
    slice('async function readDashboardMarkerState()', 'async function readDashboardPipelineState()');

async function read(answer) {
    let checks = 0;
    const context = vm.createContext({
        noCacheUrl: url => url, parsePipelineMarker: text => ({ status: text }),
        AbortController, setTimeout, clearTimeout,
        NFAAuth: { check() { checks++; } },
        fetch: async () => { if (!answer) throw new TypeError('no network'); return { ok: answer.status === 200, text: async () => answer.text, ...answer }; },
    });
    vm.runInContext(reader, context);
    return { ...await context.readDashboardMarkerState(), checks };
}

test('an ended session is checked, which leads to the login page', async () => {
    const { reliable, checks } = await read({ status: 401 });
    assert.equal(checks, 1);
    assert.equal(reliable, false);
});

test('nothing else asks for the session', async () => {
    for (const answer of [{ status: 404 }, { status: 200, text: 'collecting' }, { status: 500 }, { status: 502 }, null]) {
        assert.equal((await read(answer)).checks, 0, JSON.stringify(answer));
    }
});

test('a server that does not answer is named, and the cards stay while their report counts', async () => {
    const shown = { textContent: '12/28/2026, 11:20:14 PM — collection in progress; showing previous report' };
    let answers = true, now = 1_800_000_000_000, batches = 0;
    const manifest = { completed_at: 'T' }, serverAhead = 90_000;
    class Clock extends Date { static now() { return now; } }
    const context = vm.createContext({
        AbortController, setTimeout: () => 0, clearTimeout() {}, console, Date: Clock,
        noCacheUrl: url => url, parsePipelineMarker: text => ({ status: text }), NFAAuth: { check() {} },
        document: { getElementById: () => shown }, fetchRawDataSummary: async () => { batches++; throw new Error('enough'); },
        // The report is current for thirty minutes, by the clock of the server.
        validateDashboardManifest: (given, at) => given && at - 1_800_000_000_000 - serverAhead < 1_800_000 ? { generation: 'g' } : null,
        fetch: async url => {
            if (!answers) throw new TypeError('Failed to fetch');
            return url.endsWith('.nfa-stale') ? { status: 404, ok: false, headers: new Headers() }
                : { status: 200, ok: true, json: async () => manifest, headers: new Headers({ Date: new Date(now + serverAhead).toUTCString() }) };
        },
    });
    vm.runInContext(`let dashboardLastAnswer = null, dashboardRenderedGeneration = 'g', dashboardStatusInitialized = true,
        dashboardObservedGeneration = 'g', dashboardRefreshRequestedGeneration = 'g', dashboardPipelineState = {};
        function renderLastUpdated() { document.getElementById().textContent = '12/28/2026, 11:20:14 PM'; }` + reader +
        slice('async function readDashboardPipelineState()', '// Show the report generation time') +
        slice('async function updateNetworkStats()', '                    fetchRawDataSummary(\'lldp\'') + '])} catch (error) { return error.message; } }' +
        slice('function applyDashboardPipelineMetadata(', 'async function pollDashboardPipelineState('), context);
    const poll = async () => context.applyDashboardPipelineMetadata(await context.readDashboardPipelineState(), true);

    await poll();
    assert.equal(shown.textContent, '12/28/2026, 11:20:14 PM');
    answers = false;
    await poll(); await poll();
    assert.equal(shown.textContent, '12/28/2026, 11:20:14 PM — NFA does not answer; showing previous report');
    assert.equal(await context.updateNetworkStats(), null);
    assert.equal(batches, 0);
    now += 1_800_000;
    await poll();
    assert.equal(shown.textContent, '12/28/2026, 11:20:14 PM — NFA does not answer, so the cards show N/A');
    assert.equal(await context.updateNetworkStats(), 'enough');
    answers = true;
    await poll();
    assert.equal(shown.textContent, '12/28/2026, 11:20:14 PM');
});
