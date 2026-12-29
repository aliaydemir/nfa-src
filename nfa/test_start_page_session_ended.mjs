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

// The page's own polling and refreshing. The clock, the server, and reading and drawing the reports are the test's.
async function openPage(answer = 'report') {
    const shown = { textContent: '' }, serverAhead = 90_000;
    const state = { now: 1_800_000_000_000, answer, report: 'g', reads: 0, drawn: [], onRead() {} };
    class Clock extends Date { static now() { return state.now; } }
    const head = { headers: new Headers() };
    const context = vm.createContext({
        AbortController, setTimeout: (done, wait) => { if (wait < 1000) setImmediate(done); }, clearTimeout() {}, console, Date: Clock,
        noCacheUrl: url => url, parsePipelineMarker: text => ({ status: text }), NFAAuth: { check() {} },
        document: { getElementById: () => shown }, read: () => { state.reads++; state.onRead(); }, draw: generation => state.drawn.push(generation),
        // A report is current for thirty minutes, by the clock of the server.
        validateDashboardManifest: (given, at) => given && at - 1_800_000_000_000 - serverAhead < 1_800_000 ? { generation: given.id } : null,
        fetch: async url => {
            const marker = url.endsWith('.nfa-stale');
            if (state.answer === 'none') throw new TypeError('Failed to fetch');
            if (state.answer === 'login') return { status: 401, ok: false, ...head };
            if (marker) return { status: state.answer === 'broken marker' ? 500 : 404, ok: false, ...head };
            if (state.answer === 'broken report') return { status: 500, ok: false, ...head };
            return { status: 200, ok: true, json: async () => ({ id: state.report }), headers: new Headers({ Date: new Date(state.now + serverAhead).toUTCString() }) };
        },
    });
    vm.runInContext(`let dashboardLastAnswer = null, dashboardRenderedGeneration = null, dashboardRefreshRequestedGeneration = null,
        dashboardRefreshInFlight = false, dashboardQueuedRefreshGeneration = null, dashboardPipelineState = {};
        function renderLastUpdated() { document.getElementById().textContent = '12/28/2026, 11:20:14 PM'; }` + reader +
        slice('async function readDashboardPipelineState()', '// Show the report generation time') +
        slice('async function updateNetworkStats()', '// Fetch data directly from raw data files') +
        'read();' + slice('const verifiedPipelineState = await', '// Data fetched successfully') + 'draw(pipelineState.generation);' +
        slice('// Without a current report the cards show N/A from here on', '// Add hover effects').split('function requestDashboardRefresh(')[0] +
        slice('function requestDashboardRefresh(', 'async function pollDashboardPipelineState('), context);
    const settle = () => new Promise(resolve => setImmediate(resolve));
    const page = { shown, state,
        poll: async () => { context.applyDashboardPipelineMetadata(await context.readDashboardPipelineState(), true); for (let i = 0; i < 9; i++) await settle(); },
        everyTwoMinutes: async () => { context.requestDashboardRefresh(); for (let i = 0; i < 9; i++) await settle(); } };
    await page.poll();
    return page;
}
const WHEN = '12/28/2026, 11:20:14 PM';

test('a server that does not answer is named, and the cards stay while their report counts', async () => {
    const page = await openPage(), { shown, state } = page;
    assert.deepEqual([shown.textContent, state.drawn], [WHEN, ['g']]);
    state.answer = 'none';
    await page.poll(); await page.everyTwoMinutes();
    assert.equal(shown.textContent, WHEN + ' — NFA does not answer; showing previous report');
    assert.deepEqual(state.drawn, ['g']);
    // The report has got too old meanwhile: the cards follow the line at once, and only once.
    state.now += 1_800_000;
    await page.poll(); await page.poll(); await page.poll();
    assert.equal(shown.textContent, WHEN + ' — NFA does not answer, so the cards show N/A');
    assert.deepEqual(state.drawn, ['g', null]);
});

test('a report that gets too old while NFA answers takes the numbers away at once', async () => {
    const page = await openPage(), { state } = page;
    state.now += 1_800_000;
    await page.poll(); await page.poll();
    assert.deepEqual(state.drawn, ['g', null]);
});

test('a page that was opened while NFA started draws the report as soon as there is one', async () => {
    const page = await openPage('none'), { shown, state } = page;
    assert.match(shown.textContent, /NFA does not answer, so the cards show N\/A$/);
    state.answer = 'report';
    await page.poll(); await page.poll();
    assert.deepEqual([shown.textContent, state.drawn], [WHEN, ['g']]);
});

test('a new report that was cut off by a restart of NFA is drawn when it is back', async () => {
    const page = await openPage(), { state } = page;
    state.report = 'h';
    state.onRead = () => { state.answer = 'none'; };    // gone while the reports are read
    await page.poll(); await page.poll();
    assert.deepEqual(state.drawn, ['g']);
    state.onRead = () => {}; state.answer = 'report';
    await page.poll(); await page.poll();
    assert.deepEqual(state.drawn, ['g', 'h']);
});

test('each new report is drawn once, however long the page is open', async () => {
    const page = await openPage(), { state } = page;
    for (const report of ['h', 'i', 'j']) { state.report = report; for (let i = 0; i < 4; i++) await page.poll(); }
    assert.deepEqual(state.drawn, ['g', 'h', 'i', 'j']);
});

test('a marker that cannot be read hides no report, nor makes the page load it again and again', async () => {
    const page = await openPage('broken marker'), { state } = page;
    await page.everyTwoMinutes();
    assert.deepEqual([state.drawn.at(-1), page.shown.textContent], ['g', WHEN]);
    const before = state.reads;
    for (let i = 0; i < 6; i++) await page.poll();
    assert.equal(state.reads, before);
});

test('when only the report cannot be read, the cards stay and the line says so', async () => {
    const page = await openPage(), { shown, state } = page;
    state.answer = 'broken report';
    await page.poll(); await page.everyTwoMinutes();
    assert.deepEqual([shown.textContent, state.drawn], [WHEN + ' — NFA does not answer; showing previous report', ['g']]);
    // Back again, but for the marker: the line follows.
    state.answer = 'broken marker';
    await page.poll();
    assert.equal(shown.textContent, WHEN);
});

test('an ended session is not called a server that does not answer', async () => {
    const page = await openPage();
    page.state.answer = 'login';
    await page.poll();
    assert.equal(page.shown.textContent, WHEN);
});
