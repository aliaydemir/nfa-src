// Before the first scan there is no report, and a new container has no devices.
// That is no error: the pages said "HTTP 404", "[Errno 2]" or "Loading..." there.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => readFileSync(new URL(`../html/${name}`, import.meta.url), 'utf8');
function slice(page, from, to) {
    const begin = page.indexOf(from), end = page.indexOf(to, begin);
    assert.ok(begin > 0 && end > begin, from);
    return page.slice(begin, end);
}
function element() {
    return { textContent: '', innerHTML: '', className: '', hidden: true, style: {}, dataset: {}, children: [], rows: [],
        append(child) { this.children.push(child); }, appendChild(child) { this.children.push(child); return child; },
        setAttribute() {}, addEventListener() {}, querySelector() { return element(); } };
}
function load(source, globals = {}) {
    const elements = {}, one = id => (elements[id] ??= element());
    const context = vm.createContext({ console: { error() {} }, CustomEvent: class {}, ...globals,
        document: { getElementById: one, createElement: element, querySelectorAll: () => [], dispatchEvent() {},
            createDocumentFragment: element, documentElement: { dataset: {} } } });
    vm.runInContext(source, context);
    return { context, one };
}
const answer = (status, body) => async () => ({ ok: status === 200, status, headers: { get: () => 'application/json' }, json: async () => body, text: async () => body });
const NONE = 'No devices yet. Add them under Assets → Edit Devices.';

test('LLDP Problems does not look for a report that was never made four times', async () => {
    for (const [status, text, next] of [[404, 'No LLDP results yet. Run an LLDP check to generate the first report.', 60000], [502, '', 5000]]) {
        const timers = [];
        const page = load(slice(read('lldp-problem.html'), '        const REFRESH_INTERVAL_MS', '        function parseReportTimestamp('), {
            window: { NFAAnalysisScope: { selection: async () => ({ scope: null, names: null }) } },
            fetch: answer(status), clearTimeout() {}, setTimeout: (_call, delay) => timers.push(delay) });
        await vm.runInContext('fetchAndDisplayLLDPResults()', page.context);
        await new Promise(done => setImmediate(done));
        assert.equal(page.one('metinAlani-1').textContent, text);
        assert.deepEqual(timers, [next]);
    }
});

test('LLDP Results calls a report that was never made by that name, and has its search box', async () => {
    for (const [status, text] of [[404, 'LLDP report contains no port rows'], [502, 'Data file not found. Status: 502']]) {
        const seen = [];
        const page = load(`let pendingConnectionsRender, allConnections, scopedConnections, scopeHosts; const lldpSession = Promise.resolve(true);
            const NFAAuth = { inCableCheck: () => false, isCable: () => false }, window = { NFAAnalysisScope: { selection: async () => ({ names: null }) } };`
            + slice(read('lldp.html'), '        let lldpReportGeneration = 0;', '        // Generic table sorting functionality'), {
            fetch: answer(status), updateCsvExportAvailability() {}, populateDeviceList() {}, initDeviceSearch: () => seen.push('search'),
            showFallbackContent: error => seen.push(error.message) });
        page.one('lldp-data').replaceChildren = () => {};
        await vm.runInContext('loadLLDPData()', page.context);
        assert.deepEqual(seen, ['search', text]);
    }
});

test('a check that compared no port sends nobody to Assets who does not have that page', () => {
    for (const [cable, said] of [[false, ' Assets names the switches that did not answer.'], [true, '']]) {
        const page = load(`let allConnections, scopedConnections, scopeHosts = null, p2pDesignStatus, xcvrInvStatus, selectedDevices = [], currentFilter = 'ALL', totalConnections, successConnections, failedConnections,
            warningConnections, noInfoConnections; function parseLLDPReportData() { return []; } function updateSummaryCards() {} function setupSummaryCardEvents() {} function renderConnectionsTable() {} function populateDeviceList() {} function initDeviceSearch() {}`
            + slice(read('lldp.html'), '        function parseAndDisplayLLDPData(data) {', '        function showFallbackContent(error) {'), { NFAAuth: { inCableCheck: () => cable, isCable: () => cable } });
        const cell = element();
        page.one('lldp-data').insertRow = () => ({ insertCell: () => cell });
        vm.runInContext("parseAndDisplayLLDPData('')", page.context);
        assert.equal(cell.textContent, 'Collection complete. No ports matched the cabling plan or connected managed devices.' + said);
    }
});

test('Fabric Config says it in the list of the devices, which went on loading', async () => {
    const source = slice(read('fabric-config.html'), '        async function loadDevices() {', '        // Render device list');
    const open = async body => {
        const shown = [], page = load('let devices, ansibleDir;' + source, { fetch: answer(200, body), escapeHtml: text => text, renderDeviceList() {}, showError: text => shown.push(text) });
        await vm.runInContext('loadDevices()', page.context);
        return [page.one('device-list').innerHTML.replace(/<[^>]+>/g, ''), shown];
    };
    assert.deepEqual(await open({ success: false, no_devices: true, error: NONE }), [NONE, []]);
    assert.deepEqual(await open({ success: false, error: 'Failed to parse devices.yaml: line 3' }),
        ['Not loaded', ['Failed to load devices: Failed to parse devices.yaml: line 3']]);
});

test('Predictive does not call a scan well that read no port', async () => {
    const again = [], setTimeout = (call, delay) => again.push([call.name, delay]);
    const source = 'let allRows = []; function updateVisibleCount() {}\n'
        + slice(read('predictive.html'), "            var loadFailed = '';", '                var frag = document.createDocumentFragment();') + '}\n'
        + slice(read('predictive.html'), '            async function loadData() {', '            // Summary card click filtering');
    const open = async (status, physical, hardware = 55) => {
        const page = load(source, { window: {}, setTimeout, fetch: answer(status, { rows: [], by_device: {}, counts: {}, generated_at: '2027-01-01T02:00:13Z',
            by_family: { physical: { total: physical }, congestion: { total: physical }, hardware_control: { total: hardware } } }) });
        await vm.runInContext('loadData()', page.context);
        const row = page.one('risk-tbody').children.at(-1);
        return [row.children[0].textContent, row.className, page.one('meta-line').textContent];
    };
    assert.deepEqual((await open(200, 834)).slice(0, 2), ['No predictive warnings or critical risks detected in the latest snapshot.', 'empty-row ok']);
    assert.deepEqual((await open(200, 0)).slice(0, 2), ['The last scan read no port; no risk assessment is available.', 'empty-row']);
    const first = await open(404, 0);
    assert.match(first[2], /^No scan yet\. Once there are devices under Assets/);
    assert.equal(first[0], 'No risk assessment is available.');
    // The page that is open over the first scan finds its report
    assert.deepEqual(again.splice(0), [['loadData', 60000]]);
    // The same answer on a server that is scanned: Predictive is switched off there
    const page = load(source, { window: {}, setTimeout, fetch: async url => ({ ok: !url.includes('predictive'), status: url.includes('predictive') ? 404 : 200 }) });
    await vm.runInContext('loadData()', page.context);
    assert.equal(page.one('meta-line').textContent, 'The last scan made no report of this analysis. It may be switched off in Setup.');
    assert.deepEqual(again, []);
    assert.equal((await open(502, 0))[2], 'Predictive results could not be read (HTTP 502)');
});

test('the start page says it where the time of the last scan stands', () => {
    const page = load(slice(read('start.html'), '        function neverScanned(state) {', '        function reportCollectionState(doc) {'));
    const shown = state => {
        page.context.state = { answered: true, manifest: null, manifestValid: false, marker: null, ...state };
        vm.runInContext('renderLastUpdated(state)', page.context);
        return page.one('last-updated-time').textContent;
    };
    assert.equal(shown({}), 'N/A — no scan yet. It needs devices under Assets → Edit Devices');
    // The first scan, while it runs and when it failed: there is no previous report
    assert.equal(shown({ marker: { status: 'collecting' } }), 'N/A — collection in progress');
    assert.equal(shown({ marker: { status: 'stale' } }), 'N/A — latest collection failed');
    assert.equal(shown({ answered: false }), 'N/A');
    const scanned = { manifest: { completed_at: '2027-01-01T02:00:13Z' }, manifestValid: true };
    assert.match(shown({ ...scanned, marker: { status: 'collecting' } }), / — collection in progress; showing previous report$/);

    // Nor are the reports that it does not have yet counted as open issues
    const rest = load('let pipelineState, criticalIssues = 15;' + slice(read('start.html'), '        function neverScanned(state) {', '        // Show the report generation time')
        + slice(read('start.html'), '        function whyNotCurrent(', '        // Open issues with their breakdown')
        + 'function count() {' + slice(read('start.html'), "            document.getElementById('critical-issues').textContent = criticalIssues;", '            // Color code the health percentage') + '}');
    const counted = state => {
        rest.one('critical-tooltip').textContent = 'the breakdown';
        rest.context.state = { answered: true, manifest: null, marker: null, ...state };
        vm.runInContext('pipelineState = state; count()', rest.context);
        return [rest.one('critical-issues').textContent, rest.one('critical-tooltip').textContent];
    };
    assert.deepEqual(counted({}), ['N/A', 'Not counted: no collection has finished yet']);
    assert.deepEqual(counted({ marker: { status: 'collecting' } }), ['N/A', 'Not counted: a collection is running']);
    assert.deepEqual(counted({ marker: { status: 'stale' } }), ['N/A', 'Not counted: the last collection did not finish']);
    assert.deepEqual(counted(scanned), [15, 'the breakdown']);
});

test('Assets says it below its table: a notification would lie on Edit Devices', async () => {
    const again = [], setTimeout = (call, delay) => again.push([call.name, delay]);
    const open = async error => {
        const told = [], page = load(slice(read('assets.html'), '    async function fetchAndDisplayAssetResults() {', '    function assetWallClock(text) {'), {
            setTimeout, fetch: answer(503, { success: false, error }), assetText: value => value, setLastUpdated() {}, generateAssetTable() {},
            updateAssetsNotification: (_kind, title) => told.push(title) });
        await vm.runInContext('fetchAndDisplayAssetResults()', page.context);
        return [page.one('no-scan-yet').hidden, told];
    };
    assert.deepEqual(await open('No scan yet. Once there are devices under Edit Devices, the report appears after the first scan (every 10 minutes by default).'), [false, []]);
    assert.deepEqual(again.splice(0), [['fetchAndDisplayAssetResults', 60000]]);
    assert.deepEqual(await open('Assets report is unavailable: [Errno 13] Permission denied'), [true, ['Assets Data Unavailable']]);
    assert.deepEqual(again, []);
});

test('a report that is opened before the first scan comes by itself when it has ended', async () => {
    const script = slice(read('no-report.html'), '        function ask(opened) {', '    </script>');
    const open = async answers => {
        const timers = [], page = load(script, { location: { reload: () => timers.push('reload') }, setTimeout: (call, delay) => timers.push([call, delay]),
            fetch: async () => { const next = answers.shift(); if (next === null) throw new Error('no answer'); return { ok: next }; } });
        for (;;) {
            await new Promise(done => setImmediate(done));
            if (!answers.length) return [page.one('why').textContent, timers.at(-1)];
            const [call, delay] = timers.pop();
            assert.equal(delay, 60000);
            call();
        }
    };
    assert.deepEqual(await open([true]), ['The last scan made no report of this analysis. It may be switched off in Setup.', undefined]);
    assert.deepEqual(await open([false, null, false, true]), ['', 'reload']);

    const asked = [], page = load('let totalConnections, successConnections, failedConnections, warningConnections, noInfoConnections; function updateSummaryCards() {} function setLastUpdated() {} function loadLLDPData() {}'
        + slice(read('lldp.html'), '        function showFallbackContent(error) {', '        function parseLastModifiedHeader('), { setTimeout: (call, delay) => asked.push([call.name, delay]) });
    vm.runInContext("showFallbackContent(new Error('Data file not found. Status: 502'))", page.context);
    assert.deepEqual(asked, []);
    vm.runInContext("showFallbackContent(new Error('LLDP report contains no port rows'))", page.context);
    assert.deepEqual(asked, [['loadLLDPData', 60000]]);
});
