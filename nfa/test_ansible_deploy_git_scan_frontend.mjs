import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-deploy.html', import.meta.url), 'utf8');
function fragment(start, end) { return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))); }

const GIT_ERROR = 'fatal: not a git repository (or any of the parent directories): .git\nsecond line';
const GIT_ERROR_BANNER = 'Git status unavailable: fatal: not a git repository (or any of the parent directories): .git - ' +
    'uncommitted changes cannot be detected, so device marks and the Pending/Synchronized counts may be incomplete.';
const CLEAN_STATUS = { success: true, output: 'On branch main\nnothing to commit, working tree clean\n' };

// The two git scans with the banner helpers and the summary cards, fed by a
// fetch stub that answers get-modified-devices and git-status.
function page() {
    const elements = {};
    for (const id of ['group-vars-banner', 'group-vars-message', 'git-error-banner', 'git-error-message',
        'git-no-repo-note', 'unlisted-marks-note', 'pending-changes', 'synced-devices', 'device-search']) {
        elements[id] = { textContent: '', value: '', style: {} };
    }
    const replies = { devices: null, status: CLEAN_STATUS };
    const calls = { render: 0, requests: [] };
    const context = vm.createContext({
        console: { log() {}, warn() {}, error() {} },
        document: { getElementById: id => elements[id] || null },
        fetch: async url => {
            calls.requests.push(url);
            return { json: async () => (url.includes('action=get-modified-devices') ? replies.devices : replies.status) };
        },
        renderDeviceList: () => { calls.render++; }, getSelectedDevices: () => [], syncDeviceCheckboxes() {},
        filterDevices() {}, updateCounts() {},
    });
    // The summary cards read the device list (Pending counts listed names only)
    // and whether list-devices was refused; the six devices match the total.
    vm.runInContext(`let totalDeviceCount = 6, lastAutoScanTime = 0, deviceListError = '';
        let devices = { spine: [{ hostname: 'spine1' }, { hostname: 'spine2' }],
            leaf: [{ hostname: 'leaf1' }, { hostname: 'leaf2' }, { hostname: 'leaf3' }, { hostname: 'leaf4' }] };
        let scanModifiedDevices = new Set(), gitModifiedDevices = new Set(), modifiedDevices = new Set(), gitAnswered = false;` +
        fragment('        function rebuildModifiedDevices()', '        // Cache configuration') +
        fragment('        // Show the "git status unavailable" banner', '        async function loadDevices()') +
        fragment('        function updateSummaryCards()', '        // Device search/filter functionality') + `
        globalThis.marks = () => JSON.stringify([...modifiedDevices].sort());
        globalThis.setScanMarks = hosts => { scanModifiedDevices = new Set(hosts); rebuildModifiedDevices(); };`, context);
    return { context, elements, replies, calls, marks: () => JSON.parse(context.marks()) };
}

for (const scan of ['silentGitScan', 'quickGitScan']) {
    test(`${scan}: a git failure is shown and keeps the last known marks`, async () => {
        const { context, elements, replies, calls, marks } = page();
        replies.devices = { success: true, modified_devices: ['spine1'], count: 1 };
        await context[scan]();
        assert.deepEqual(marks(), ['spine1']);
        assert.equal(elements['git-error-banner'].style.display, 'none');
        assert.equal(elements['pending-changes'].textContent, 1);

        const renders = calls.render;
        replies.devices = { success: false, error: GIT_ERROR };
        await context[scan]();
        assert.deepEqual(marks(), ['spine1']);
        assert.equal(elements['git-error-banner'].style.display, 'flex');
        assert.equal(elements['git-error-message'].textContent, GIT_ERROR_BANNER);
        // Nothing is repainted as clean.
        assert.equal(calls.render, renders);
        assert.equal(elements['pending-changes'].textContent, 1);

        replies.devices = { success: true, modified_devices: [], count: 0 };
        await context[scan]();
        assert.deepEqual(marks(), []);
        assert.equal(elements['git-error-banner'].style.display, 'none');
        assert.equal(elements['pending-changes'].textContent, 0);
    });

    test(`${scan}: pending changes are a dash until git or a Config Scan has answered`, async () => {
        const { context, elements, replies } = page();
        replies.devices = { success: false, error: GIT_ERROR };
        await context[scan]();
        context.updateSummaryCards();
        assert.equal(elements['pending-changes'].textContent, '-');          // a green 0 beside "Git status unavailable"
        replies.devices = { success: true, modified_devices: [], count: 0 };
        await context[scan]();
        assert.equal(elements['pending-changes'].textContent, 0);
    });

    test(`${scan}: a failure without an error text still shows the banner`, async () => {
        const { context, elements, replies } = page();
        replies.devices = { success: false };
        await context[scan]();
        assert.equal(elements['git-error-banner'].style.display, 'flex');
        assert.ok(elements['git-error-message'].textContent.startsWith('Git status unavailable: unknown error - '));
    });

    test(`${scan}: a group_vars change raises the banner and marks no device`, async () => {
        const { context, elements, replies, calls, marks } = page();
        replies.devices = { success: true, modified_devices: [], count: 0 };
        replies.status = { success: true, output: 'Changes not staged for commit:\n' +
            '\tmodified:   inventory/group_vars/all/port_profiles.yaml\n\tmodified:   inventory/group_vars/leaf/vlans.yaml\n' };
        await context[scan]();
        assert.deepEqual(marks(), []);
        assert.equal(elements['group-vars-banner'].style.display, 'flex');
        assert.equal(elements['group-vars-message'].textContent, 'Group variables changed: all, leaf');
        assert.ok(calls.requests.some(url => url.includes('action=git-status')));

        replies.status = CLEAN_STATUS;
        await context[scan]();
        assert.equal(elements['group-vars-banner'].style.display, 'none');
    });

    test(`${scan}: never clears marks that came from a Config Scan`, async () => {
        const { context, replies, marks } = page();
        context.setScanMarks(['leaf1']);
        replies.devices = { success: true, modified_devices: [], count: 0 };
        await context[scan]();
        assert.deepEqual(marks(), ['leaf1']);
        replies.devices = { success: false, error: GIT_ERROR };
        await context[scan]();
        assert.deepEqual(marks(), ['leaf1']);
    });
}

test('the page carries the git failure banner and says what Pending means', () => {
    assert.match(source, /<div id="git-error-banner" class="group-vars-banner" style="display: none;">[\s\S]*?<span id="git-error-message"><\/span>\s*<\/div>/);
    assert.ok(source.includes('<div class="summary-note">Pending = devices that differed in the last Config Scan, ' +
        'plus devices with uncommitted host_vars. Changes that were committed but not deployed, and group_vars changes, ' +
        'only show up after Generate and a Config Scan.</div>'));
    assert.ok(source.includes('Synchronized counts devices checked in the last Config Scan with no pending changes.'));
    // A scan compares the generated files: alone it called every device synchronized
    assert.ok(source.includes('Run <strong>Generate</strong> for all devices, then <strong>Config Scan</strong>'));
});
