import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-deploy.html', import.meta.url), 'utf8');
function fragment(start, end) {
    const from = source.indexOf(start);
    assert.ok(from >= 0 && source.indexOf(end, from) > from, `fragment ${start.trim()} .. ${end.trim()}`);
    return source.slice(from, source.indexOf(end, from));
}
const escapeHtml = value => String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

const GIT_ERROR = 'fatal: not a git repository (or any of the parent directories): .git';
const NO_REPO_NOTE = '<div id="git-no-repo-note" class="summary-note" style="display: none;">This project is not a git repository, ' +
    'so uncommitted host_vars are not detected: Pending shows only what the last Config Scan found.</div>';
const UNLISTED_NOTE = '<div class="summary-note" id="unlisted-marks-note" style="display: none;"></div>';
const UNLISTED_TAIL = ' Each is a host_vars file without an inventory host, or a scan result for a device no longer in the inventory; ' +
    'it cannot be selected or deployed here.';

// The two git scans with the banner helpers and the summary cards over a list
// of six devices, fed by a fetch stub (the harness of
// test_ansible_deploy_git_scan_frontend.mjs).
function scanPage() {
    const elements = {};
    for (const id of ['group-vars-banner', 'group-vars-message', 'git-error-banner', 'git-error-message', 'git-no-repo-note',
        'unlisted-marks-note', 'pending-changes', 'synced-devices', 'device-search']) {
        elements[id] = { textContent: '', value: '', style: {} };
    }
    elements['git-no-repo-note'].style.display = 'none';
    elements['unlisted-marks-note'].style.display = 'none';
    const replies = { devices: null, status: { success: true, output: 'nothing to commit, working tree clean\n' } };
    const calls = { render: 0 };
    const context = vm.createContext({
        console: { log() {}, warn() {}, error() {} },
        document: { getElementById: id => elements[id] || null },
        fetch: async url => ({ json: async () => (url.includes('action=get-modified-devices') ? replies.devices : replies.status) }),
        renderDeviceList: () => { calls.render++; }, getSelectedDevices: () => [], syncDeviceCheckboxes() {}, filterDevices() {}, updateCounts() {},
    });
    vm.runInContext(`let totalDeviceCount = 6, lastAutoScanTime = 0, deviceListError = '';
        let devices = { spine: [{ hostname: 'spine1' }, { hostname: 'spine2' }],
            leaf: [{ hostname: 'leaf1' }, { hostname: 'leaf2' }, { hostname: 'leaf3' }, { hostname: 'leaf4' }] };
        let scanModifiedDevices = new Set(), gitModifiedDevices = new Set(), modifiedDevices = new Set(), gitAnswered = false;` +
        fragment('        function rebuildModifiedDevices()', '        // Cache configuration') +
        fragment('        // Show the "git status unavailable" banner', '        async function loadDevices()') +
        fragment('        function updateSummaryCards()', '        // Device search/filter functionality') + `
        checkedDevices = new Set(Object.values(devices).flat().map(d => d.hostname));
        globalThis.marks = () => JSON.stringify([...modifiedDevices].sort());
        globalThis.setScanMarks = hosts => { scanModifiedDevices = new Set(hosts); rebuildModifiedDevices(); };`, context);
    return { context, elements, replies, calls, marks: () => JSON.parse(context.marks()) };
}

// ---- a project that is not under git ----
for (const scan of ['silentGitScan', 'quickGitScan']) {
    test(`${scan}: a project without git gets the plain note, a git fault keeps the banner`, async () => {
        const { context, elements, replies, marks } = scanPage();
        context.setScanMarks(['leaf1']);
        replies.devices = { success: false, no_repository: true, error: GIT_ERROR };
        await context[scan]();
        assert.equal(elements['git-error-banner'].style.display, 'none');
        assert.equal(elements['git-no-repo-note'].style.display, '');
        assert.deepEqual(marks(), ['leaf1']);

        // The same git text from a damaged repository is a fault.
        replies.devices = { success: false, no_repository: false, error: GIT_ERROR };
        await context[scan]();
        assert.equal(elements['git-error-banner'].style.display, 'flex');
        assert.ok(elements['git-error-message'].textContent.startsWith('Git status unavailable: fatal: not a git repository'));
        assert.equal(elements['git-no-repo-note'].style.display, 'none');
        assert.deepEqual(marks(), ['leaf1']);

        replies.devices = { success: false, no_repository: true, error: GIT_ERROR };
        await context[scan]();
        assert.equal(elements['git-error-banner'].style.display, 'none');
        assert.equal(elements['git-no-repo-note'].style.display, '');

        replies.devices = { success: true, modified_devices: [], count: 0 };
        await context[scan]();
        assert.equal(elements['git-error-banner'].style.display, 'none');
        assert.equal(elements['git-no-repo-note'].style.display, 'none');
        assert.deepEqual(marks(), ['leaf1']);
    });

    test(`${scan}: a repository that is gone takes its uncommitted marks along, a git fault keeps them`, async () => {
        const { context, elements, replies, calls, marks } = scanPage();
        context.setScanMarks(['spine2']);
        replies.devices = { success: true, modified_devices: ['leaf1', 'leaf2', 'new-sw-01'], count: 3 };
        replies.status = { success: true, output: ' M inventory/group_vars/all/sw_port_profiles.yaml\n' };
        await context[scan]();
        assert.deepEqual(marks(), ['leaf1', 'leaf2', 'new-sw-01', 'spine2']);
        assert.equal(elements['pending-changes'].textContent, 3);
        assert.equal(elements['unlisted-marks-note'].style.display, '');
        assert.equal(elements['group-vars-banner'].style.display, 'flex');

        // A fault says nothing about the tree: what git said last stays.
        let renders = calls.render;
        replies.devices = { success: false, no_repository: false, error: GIT_ERROR };
        await context[scan]();
        assert.deepEqual(marks(), ['leaf1', 'leaf2', 'new-sw-01', 'spine2']);
        assert.equal(elements['pending-changes'].textContent, 3);
        assert.equal(elements['group-vars-banner'].style.display, 'flex');
        assert.equal(calls.render, renders);

        // No repository: nothing is uncommitted, and the note about Pending is true again.
        replies.devices = { success: false, no_repository: true, error: GIT_ERROR };
        await context[scan]();
        assert.equal(elements['git-no-repo-note'].style.display, '');
        assert.equal(elements['git-error-banner'].style.display, 'none');
        assert.deepEqual(marks(), ['spine2']);
        assert.equal(calls.render, renders + 1);
        assert.equal(elements['pending-changes'].textContent, 1);
        assert.equal(elements['synced-devices'].textContent, 5);
        assert.equal(elements['unlisted-marks-note'].style.display, 'none');
        assert.equal(elements['group-vars-banner'].style.display, 'none');

        // Nothing left to drop: the next scan of the same project repaints nothing.
        renders = calls.render;
        await context[scan]();
        assert.deepEqual(marks(), ['spine2']);
        assert.equal(calls.render, renders);
    });

    test(`${scan}: only an explicit no_repository:true hides the banner`, async () => {
        for (const reply of [{ success: false, error: GIT_ERROR }, { success: false, no_repository: 'true', error: GIT_ERROR },
            { success: false, no_repository: true }]) {
            const { context, elements, replies } = scanPage();
            replies.devices = reply;
            await context[scan]();
            const plainNote = reply.no_repository === true;
            assert.equal(elements['git-error-banner'].style.display, plainNote ? 'none' : 'flex', JSON.stringify(reply));
            assert.equal(elements['git-no-repo-note'].style.display, plainNote ? '' : 'none', JSON.stringify(reply));
        }
    });

    // ---- marks of names that have no row ----
    test(`${scan}: marks of names that are not in the device list are named, not counted`, async () => {
        const { context, elements, replies, marks } = scanPage();
        const note = elements['unlisted-marks-note'];
        replies.devices = { success: true, modified_devices: ['leaf1', 'new-sw-01', 'tor-renamed-9'], count: 3 };
        await context[scan]();
        assert.deepEqual(marks(), ['leaf1', 'new-sw-01', 'tor-renamed-9']);
        assert.equal(elements['pending-changes'].textContent, 1);
        assert.equal(elements['synced-devices'].textContent, 5);
        assert.equal(note.style.display, '');
        assert.equal(note.textContent, 'Not counted: 2 pending mark(s) for names that are not in the device list: new-sw-01, tor-renamed-9.' + UNLISTED_TAIL);

        context.setScanMarks(['spine2', 'gone-switch-9']);
        replies.devices = { success: true, modified_devices: ['leaf1'], count: 1 };
        await context[scan]();
        assert.equal(elements['pending-changes'].textContent, 2);
        assert.equal(elements['synced-devices'].textContent, 4);
        assert.equal(note.textContent, 'Not counted: 1 pending mark(s) for names that are not in the device list: gone-switch-9.' + UNLISTED_TAIL);

        context.setScanMarks(['spine2']);
        replies.devices = { success: true, modified_devices: [], count: 0 };
        await context[scan]();
        assert.equal(elements['pending-changes'].textContent, 1);
        assert.equal(elements['synced-devices'].textContent, 5);
        assert.equal(note.style.display, 'none');
    });
}

test('a long list of unmatched names is cut after ten', () => {
    const { context, elements } = scanPage();
    const gone = Array.from({ length: 12 }, (_, i) => 'gone-' + String(12 - i).padStart(2, '0'));
    context.setScanMarks(gone);
    context.updateSummaryCards();
    assert.equal(elements['pending-changes'].textContent, 0);
    assert.equal(elements['synced-devices'].textContent, 6);
    assert.equal(elements['unlisted-marks-note'].textContent, 'Not counted: 12 pending mark(s) for names that are not in the device list: ' +
        'gone-01, gone-02, gone-03, gone-04, gone-05, gone-06, gone-07, gone-08, gone-09, gone-10, and 2 more.' + UNLISTED_TAIL);
});

test('the page carries the two notes under the captions of the cards', () => {
    assert.ok(source.includes(NO_REPO_NOTE));
    assert.ok(source.includes(UNLISTED_NOTE));
    const captions = source.indexOf('<div class="summary-note">Synchronized counts devices checked');
    assert.ok(captions >= 0 && captions < source.indexOf(UNLISTED_NOTE) && source.indexOf(UNLISTED_NOTE) < source.indexOf(NO_REPO_NOTE));
    assert.ok(source.indexOf(NO_REPO_NOTE) < source.indexOf('<!-- Group Vars Warning Banner -->'));
});

// ---- list-devices refused ----
const REFUSAL = 'Runtime configuration is missing or unreadable; run install.sh to repair this installation.';

// loadDevices with the list renderer and the cards; list-devices and the git scan are answered by the stub.
function listPage(listDevicesReply, scanMarks, gitReply, old = [], none = []) {
    const elements = {};
    for (const id of ['device-list', 'total-devices', 'pending-changes', 'synced-devices', 'unlisted-marks-note', 'old-files-note']) {
        elements[id] = { textContent: '-', innerHTML: 'Loading devices...', style: {} };
    }
    const context = vm.createContext({
        console: { log() {}, warn() {}, error() {} },
        document: { getElementById: id => elements[id] || null },
        // A function stands for the response itself: it returns one, or throws like a request that got no answer.
        fetch: async url => (url.includes('action=list-devices') && typeof listDevicesReply === 'function' ? listDevicesReply()
            : { ok: true, status: 200, json: async () => (url.includes('action=list-devices') ? listDevicesReply : gitReply) }),
        updateCounts() {}, updateLastUpdated() {}, showGitScanError() {}, getSelectedDevices: () => [],
        refreshGroupVarsBanner: async () => new Set(), escapeHtml, loadDeployedFiles: () => ({}), loadDeployCleared: () => ({}), scanMarksTime: 0, checkGenerateState: async () => ({ stale_devices: old, missing_devices: none }),
    });
    vm.runInContext(`let devices = {}, totalDeviceCount = 0, deviceListError = '';
        let scanModifiedDevices = new Set(${JSON.stringify(scanMarks)}), gitModifiedDevices = new Set(), modifiedDevices = new Set(), gitAnswered = false;
        async function applyScanCache() { checkedDevices = new Set(Object.values(devices).flat().map(d => d.hostname)); rebuildModifiedDevices(); return scanModifiedDevices.size > 0; }` +
        fragment('        function rebuildModifiedDevices()', '        // Cache configuration') +
        fragment('        async function loadDevices()', '        // Cache management functions') +
        fragment('        function updateSummaryCards()', '        // Device search/filter functionality') +
        fragment('        function renderDeviceList()', '        function selectModified()'), context);
    return { context, elements };
}

test('a refused device list shows the backend error and no Synchronized count', async () => {
    const { context, elements } = listPage({ success: false, error: REFUSAL }, ['leaf01', 'leaf02'], { success: true, modified_devices: [] });
    await context.loadDevices();
    assert.equal(elements['device-list'].innerHTML,
        `<div class="output-placeholder" style="color: #f44336;">Could not load the device list: ${REFUSAL}</div>`);
    assert.equal(elements['total-devices'].textContent, '-');
    // Pending comes from the scan cache and git, which do not depend on the list.
    assert.equal(elements['pending-changes'].textContent, 2);
    assert.equal(elements['synced-devices'].textContent, '-');
    // An unknown list is not a list without these names.
    assert.equal(elements['unlisted-marks-note'].style.display, 'none');
});

test('what the cards leave over is named, with the reason', async () => {
    const names = [1, 2, 3, 4].map(n => `leaf0${n}`), list = { success: true, devices: { leaf: names.map(hostname => ({ hostname })) } };
    const open = async ({ old = [], none = [], marks = [], git = [], checked = null }) => {
        const { context, elements } = listPage(list, marks, { success: true, modified_devices: git }, old, none);
        if (checked) vm.runInContext(`applyScanCache = async () => { checkedDevices = new Set(${JSON.stringify(checked)}); rebuildModifiedDevices(); return true; }`, context);
        await context.loadDevices();
        const note = elements['old-files-note'];
        return [elements['pending-changes'].textContent, elements['synced-devices'].textContent, note.style.display === 'none' ? '' : note.textContent.replace('Neither pending nor synchronized: ', '')];
    };
    const OLD = 'generated files are older than the variables or templates. Run Generate, then Config Scan.';
    assert.deepEqual(await open({}), [0, 4, '']);
    assert.deepEqual(await open({ old: ['leaf01', 'leaf03', 'gone'] }), [0, 2, `2 device(s): leaf01, leaf03. Their ${OLD}`]);
    // Edited and not generated: git names it, so it is pending
    assert.deepEqual(await open({ old: ['leaf01'], git: ['leaf01'] }), [1, 3, '']);
    assert.deepEqual(await open({ old: names, marks: ['leaf02'] }), [1, 0, `3 device(s): leaf01, leaf03, leaf04. Their ${OLD}`]);
    // The scan that this page saved has left them out already
    assert.deepEqual(await open({ old: ['leaf01'], checked: ['leaf02', 'leaf03', 'leaf04'] }), [0, 3, `1 device(s): leaf01. Their ${OLD}`]);
    assert.deepEqual(await open({ old: ['leaf01'], checked: ['leaf02', 'leaf03'] }), [0, 2, `2 device(s): leaf01, leaf04. 1 of their ${OLD}`]);
    assert.deepEqual(await open({ checked: ['leaf02', 'leaf03', 'leaf04', 'gone'] }),
        [0, 3, '1 device(s): leaf01. The last Config Scan did not compare them, or their files are newer. Run it again.']);
    // A firewall of the inventory has no generated file: another Config Scan does not compare it either
    const NONE = 'No generated file to compare with. For a new switch, run Generate.';
    assert.deepEqual(await open({ none: ['leaf04'], checked: ['leaf01', 'leaf02', 'leaf03'] }), [0, 3, `1 device(s): leaf04. ${NONE}`]);
    assert.deepEqual(await open({ old: ['leaf02'], none: ['leaf04'], checked: ['leaf01', 'leaf02', 'leaf03'] }),
        [0, 2, `1 device(s): leaf02. Their ${OLD} 1 device(s): leaf04. ${NONE}`]);
});

test('the error survives the repaint of the following git scan and is escaped', async () => {
    const { context, elements } = listPage({ success: false, error: 'No device <b>inventory</b> found' }, [],
        { success: true, modified_devices: ['leaf01', 'leaf02', 'spine01'] });
    await context.loadDevices();
    assert.ok(elements['device-list'].innerHTML.includes('Could not load the device list: No device &lt;b&gt;inventory&lt;/b&gt; found'));
    assert.equal(elements['pending-changes'].textContent, 3);
    assert.equal(elements['synced-devices'].textContent, '-');
    assert.equal(elements['unlisted-marks-note'].style.display, 'none');
});

test('a refusal without an error text, or an answer without a list, still says the list could not be loaded', async () => {
    for (const reply of [{ success: false }, { success: true }, null]) {
        const { context, elements } = listPage(reply, [], { success: true, modified_devices: [] });
        await context.loadDevices();
        assert.ok(elements['device-list'].innerHTML.includes('Could not load the device list: unknown error'), JSON.stringify(reply));
        assert.equal(elements['synced-devices'].textContent, '-');
    }
});

// ---- list-devices without a JSON answer ----
const PANEL = reason => `<div class="output-placeholder" style="color: #f44336;">Could not load the device list: ${reason}</div>`;
const NOT_JSON = 'Unexpected token \'<\', "<html>\r\n<h"... is not valid JSON';

test('a gateway error page instead of the device list leaves its reason in the panel through the git scans', async () => {
    const badGateway = () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError(NOT_JSON); } });
    const { context, elements } = listPage(badGateway, ['leaf01'], { success: true, modified_devices: ['leaf02', 'leaf03', 'spine01'] });
    await context.loadDevices();
    // Once more, as the timer does it: every repaint of a git scan keeps the reason.
    for (const again of [false, true]) {
        if (again) await context.quickGitScan();
        assert.equal(elements['device-list'].innerHTML, PANEL('HTTP 502: ' + escapeHtml(NOT_JSON)));
        assert.equal(elements['total-devices'].textContent, '-');
        // The scan cache and git are read as after a refusal.
        assert.equal(elements['pending-changes'].textContent, 4);
        assert.equal(elements['synced-devices'].textContent, '-');
        assert.equal(elements['unlisted-marks-note'].style.display, 'none');
    }
});

test('a request for the device list that gets no answer, or an empty one, says so in the panel', async () => {
    const git = { success: true, modified_devices: ['leaf02'] };
    const noAnswer = listPage(() => { throw new TypeError('Failed to fetch'); }, [], git);
    await noAnswer.context.loadDevices();
    assert.equal(noAnswer.elements['device-list'].innerHTML, PANEL('Failed to fetch'));
    assert.equal(noAnswer.elements['pending-changes'].textContent, 1);
    assert.equal(noAnswer.elements['synced-devices'].textContent, '-');

    // An empty answer with status 200 is not an HTTP failure.
    const empty = listPage(() => ({ ok: true, status: 200, json: async () => { throw new SyntaxError('Unexpected end of JSON input'); } }), [], git);
    await empty.context.loadDevices();
    assert.equal(empty.elements['device-list'].innerHTML, PANEL('Unexpected end of JSON input'));
    assert.equal(empty.elements['synced-devices'].textContent, '-');

    const silent = listPage(() => { throw null; }, [], git);
    await silent.context.loadDevices();
    assert.equal(silent.elements['device-list'].innerHTML, PANEL('unknown error'));
});

test('after the nightly scan nothing is synchronized whose generated file is old', async () => {
    // group_vars was changed in the evening: "synchronized 5" in the morning, and Validate called all five files old
    const good = { success: true, devices: { leaf: [{ hostname: 'leaf01' }, { hostname: 'leaf02' }, { hostname: 'leaf03' }] } };
    const { context, elements } = listPage(good, ['leaf01'], { success: true, modified_devices: [] }, ['leaf01', 'leaf02']);
    await context.loadDevices();
    assert.deepEqual([elements['pending-changes'].textContent, elements['synced-devices'].textContent], [1, 1]);
});

test('a loaded list keeps Total, Pending and Synchronized, also after an earlier refusal', async () => {
    const good = { success: true, devices: { leaf: [{ hostname: 'leaf01' }, { hostname: 'leaf02' }], spine: [{ hostname: 'spine01' }] } };
    const { context, elements } = listPage(good, ['leaf01', 'leaf02'], { success: true, modified_devices: [] });
    await context.loadDevices();
    assert.equal(elements['total-devices'].textContent, 3);
    assert.equal(elements['pending-changes'].textContent, 2);
    assert.equal(elements['synced-devices'].textContent, 1);
    assert.ok(!elements['device-list'].innerHTML.includes('Could not load'));

    const retried = listPage({ success: false, error: REFUSAL }, ['leaf01'], { success: true, modified_devices: [] });
    await retried.context.loadDevices();
    assert.equal(retried.elements['synced-devices'].textContent, '-');
    vm.runInContext('fetch = async url => ({ json: async () => (url.includes("action=list-devices") ? ' + JSON.stringify(good) +
        ' : { success: true, modified_devices: [] }) })', retried.context);
    await retried.context.loadDevices();
    assert.equal(retried.elements['total-devices'].textContent, 3);
    assert.equal(retried.elements['synced-devices'].textContent, 2);
    assert.ok(!retried.elements['device-list'].innerHTML.includes('Could not load'));
});

// ---- a re-render keeps the ticks and the search ----
// renderDeviceList with recording stubs: what it does around the rebuild of the list.
function rerender(searchText, ticked) {
    const log = [];
    const list = { set innerHTML(value) { log.push('rebuild'); }, get innerHTML() { return ''; } };
    const context = vm.createContext({
        document: { getElementById: id => ({ 'device-list': list, 'device-search': { value: searchText }, 'total-devices': { textContent: '' } }[id] || null) },
        escapeHtml,
        getSelectedDevices: () => { log.push('snapshot'); return ticked; },
        syncDeviceCheckboxes: (hostname, checked) => { log.push(`tick ${hostname} ${checked}`); },
        filterDevices: query => { log.push(`search ${JSON.stringify(query)}`); },
        updateCounts: () => { log.push('counts'); },
    });
    vm.runInContext(`let totalDeviceCount = 0, deviceListError = '', devices = { lab: [{ hostname: 'leaf-01' }, { hostname: 'leaf-02' }, { hostname: 'spine-01' }] };
        let scanModifiedDevices = new Set(['leaf-01']), modifiedDevices = new Set(['leaf-01']);` +
        fragment('        function renderDeviceList()', '        function selectModified()'), context);
    context.renderDeviceList();
    return log;
}

test('re-rendering the device list keeps the ticks and re-applies the search', () => {
    // The selection is read before the rebuild and put back after it.
    assert.deepEqual(rerender('leaf-01', ['leaf-01', 'spine-01']),
        ['snapshot', 'rebuild', 'tick leaf-01 true', 'tick spine-01 true', 'search "leaf-01"', 'counts']);
});

test('re-rendering with an empty search box only restores the ticks', () => {
    assert.deepEqual(rerender('', ['leaf-02']), ['snapshot', 'rebuild', 'tick leaf-02 true', 'counts']);
    assert.deepEqual(rerender('', []), ['snapshot', 'rebuild', 'counts']);
});

test('Config Scan, the deploy outcome and the first git scan repaint through renderDeviceList', () => {
    for (const [start, end] of [
        ['        async function scanFabric()', '        // Ask the validator whether the generated dir'],
        ['        function applyDeployOutcome(', '        function finalizeDeploy('],
        ['        async function quickGitScan()', '        // Device search/filter functionality'],
    ]) {
        const body = fragment(start, end);
        assert.match(body, /renderDeviceList\(\);/, start.trim());
        assert.doesNotMatch(body, /\.innerHTML\s*=/, start.trim());
    }
});

// ---- the "Generate Recommended" advisory ----
// checkGenerateState and runDeploy against a canned validate answer; returns the first dialog.
async function firstDialog(selected, validateAnswer) {
    const dialogs = [];
    const requests = [];
    const context = vm.createContext({
        console: { log() {}, warn() {}, error() {} }, encodeURIComponent,
        getSelectedDevices: () => selected, getHiddenSelectedDevices: () => [], diffedFiles: {},
        document: { getElementById: () => ({ value: '' }) },
        fetch: async (url, options) => { requests.push([url, options.method, options.body]); return { json: async () => validateAnswer }; },
        confirmAsync: async (message, title) => { dialogs.push({ title, message }); return false; },
        ansibleApiCall: async () => { throw new Error('nothing is deployed in this test'); },
        showAlert() {}, showLoading() {}, clearOutput() {}, appendOutput() {},
    });
    vm.runInContext(fragment('        async function checkGenerateState(hosts)', '        // Parse the ansible PLAY RECAP') +
        fragment('        async function runDeploy()', '        // Custom Alert Modal'), context);
    await context.runDeploy();
    // In the body: the names of 100 switches did not fit in the address, and nobody was asked
    assert.deepEqual(requests, [['/edit-config?action=validate&state=only', 'POST', `devices=${encodeURIComponent(selected.join(','))}`]]);
    assert.equal(dialogs.length, 1);
    return dialogs[0];
}
const ADVISORY_HEAD = 'Generated configs look out of date. Run Generate/Validate first for accurate results.\n';

test('the advisory appears when every selected device lacks a generated config', async () => {
    const dialog = await firstDialog(['tor1', 'tor2'], { success: false, needs_generate: true,
        generate_state: { missing_devices: ['tor1', 'tor2'], stale_devices: [], needs_generate: true },
        error: 'No generated config for tor1,tor2. Run Generate first.' });
    assert.equal(dialog.title, 'Generate Recommended');
    assert.equal(dialog.message, ADVISORY_HEAD + '\nMissing generated config (2):\ntor1\ntor2\n\nDeploy anyway?');
});

test('the advisory appears when the generated folder does not exist and names the selected devices', async () => {
    const dialog = await firstDialog(['tor1', 'leaf1'], { success: false, needs_generate: true,
        error: 'Generated config directory not found. Run Generate first to build device configs.' });
    assert.equal(dialog.title, 'Generate Recommended');
    assert.equal(dialog.message, ADVISORY_HEAD + '\nMissing generated config (2):\ntor1\nleaf1\n\nDeploy anyway?');
});

test('a validate answer that names one missing device still raises the advisory', async () => {
    const dialog = await firstDialog(['tor1', 'leaf1'], { success: true, valid: false,
        generate_state: { missing_devices: ['tor1'], stale_devices: [], needs_generate: true }, result: {} });
    assert.equal(dialog.title, 'Generate Recommended');
    assert.equal(dialog.message, ADVISORY_HEAD + '\nMissing generated config (1):\ntor1\n\nDeploy anyway?');
});

test('no advisory without a stated need to generate', async () => {
    for (const answer of [
        { success: true, valid: true, generate_state: { missing_devices: [], stale_devices: [], needs_generate: false }, result: {} },
        { success: false, generate_state: { missing_devices: [], stale_devices: [], needs_generate: false }, error: 'Validator crashed' },
        { success: false, error: 'Validator script not found' },
        { success: false, error: 'Ansible not configured. Validation requires Ansible inventory.' },
        null,
    ]) {
        assert.equal((await firstDialog(['leaf1'], answer)).title, 'Confirm Deploy', JSON.stringify(answer));
    }
});
