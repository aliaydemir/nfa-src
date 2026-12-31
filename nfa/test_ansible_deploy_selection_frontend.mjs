import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/fabric-deploy.html', import.meta.url), 'utf8');
function fragment(start, end) { return source.slice(source.indexOf(start), source.indexOf(end, source.indexOf(start))); }
function stubElements() {
    const elements = {};
    return id => elements[id] || (elements[id] = { textContent: '', value: '', style: {} });
}
const hosts = Array.from({ length: 12 }, (_, i) => 'h' + String(i + 1).padStart(2, '0'));

// A checked device checkbox whose row the search hides or shows.
function checkbox(value, hidden) {
    return { value, checked: true, closest: selector => (selector === '.device-item'
        ? { classList: { contains: name => name === 'search-hidden' && hidden } } : null) };
}

test('selected devices hidden by the search are counted once per host next to the search box', () => {
    const element = stubElements();
    const checked = [checkbox('a', false), checkbox('b', true), checkbox('b', true), checkbox('c', true)];
    const context = vm.createContext({ document: { getElementById: element, querySelectorAll: () => checked } });
    vm.runInContext(fragment('        function updateCounts()', '        // Sync checkboxes for same device across groups') +
        fragment('        function getSelectedDevices()', '        function showLoading('), context);
    assert.deepEqual([...context.getHiddenSelectedDevices()], ['b', 'c']);
    assert.deepEqual([...context.getSelectedDevices()], ['a', 'b', 'c']);
    context.updateCounts();
    assert.equal(element('action-selected-count').textContent, 3);
    assert.equal(element('selected-devices').textContent, 3);
    assert.equal(element('hidden-selected-note').textContent, '2 of 3 selected device(s) are not shown by this search');
    assert.equal(element('hidden-selected-note').style.display, '');

    checked.splice(1);
    context.updateCounts();
    assert.equal(element('action-selected-count').textContent, 1);
    assert.equal(element('hidden-selected-note').textContent, '');
    assert.equal(element('hidden-selected-note').style.display, 'none');
});

test('changing or clearing the search refreshes the hidden-selection note', () => {
    let refreshed = 0;
    const context = vm.createContext({
        updateCounts: () => { refreshed++; },
        document: { getElementById: stubElements(), querySelectorAll: () => [] },
    });
    vm.runInContext(fragment('        function filterDevices(query)', '        function renderDeviceList()'), context);
    context.filterDevices('leaf');
    assert.equal(refreshed, 1);
    context.filterDevices('');
    assert.equal(refreshed, 2);
});

test('the page has a place for the hidden-selection note under the search box', () => {
    assert.match(source, /<span id="device-search-count" class="device-search-count"><\/span>\s*<\/div>\s*<div id="hidden-selected-note" class="device-search-count" style="display:none;[^"]*"><\/div>\s*<div class="device-list" id="device-list">/);
});

// Runs runDeploy up to its confirmations; the deploy itself is declined.
async function deployConfirmations(hidden, generateState, diffed = {}) {
    const confirmations = [];
    let submitted = 0;
    const context = vm.createContext({
        getSelectedDevices: () => hosts, getHiddenSelectedDevices: () => hidden, diffedFiles: { ...diffed },
        document: { getElementById: id => (id === 'device-search' ? { value: ' h01 ' } : null) },
        checkGenerateState: async () => generateState,
        confirmAsync: async (message, title) => { confirmations.push({ title, message }); return title !== 'Confirm Deploy'; },
        ansibleApiCall: async () => { submitted++; return {}; },
        showAlert() {}, showLoading() {}, clearOutput() {}, appendOutput() {},
    });
    vm.runInContext(fragment('        async function runDeploy()', '        // Custom Alert Modal'), context);
    await context.runDeploy();
    assert.equal(submitted, 0);
    return confirmations;
}

test('the deploy confirmation says how many selected devices the search hides', async () => {
    const base = 'Are you sure you want to deploy to 12 device(s)?\n\nDevices:\n' + hosts.slice(0, 10).join('\n') + '\n... and 2 more';
    const tail = '\n\nThis will apply changes to live network devices!';
    // Nothing hidden: the text is the one the page always showed.
    assert.equal((await deployConfirmations([], null))[0].message, base + tail);
    assert.equal((await deployConfirmations(hosts.slice(1), null))[0].message, base +
        '\n\nWARNING: 11 of these 12 device(s) are not shown by the current search "h01":\n' +
        hosts.slice(1, 11).join(', ') + ' ... and 1 more' + tail);
    assert.equal((await deployConfirmations(['h02'], null))[0].message, base +
        '\n\nWARNING: 1 of these 12 device(s) are not shown by the current search "h01":\nh02' + tail);
});

test('"Modified" ticks every row of a device', () => {
    // It stands in [leafs] and in [dc1], and was deployed with one of its two rows unticked
    const rows = [['leafs', 'a'], ['dc1', 'a'], ['dc1', 'b']].map(([group, value]) => ({ value, dataset: { group }, checked: true }));
    const groups = { 'group-leafs': { checked: true }, 'group-dc1': { checked: true } };
    const context = vm.createContext({ modifiedDevices: new Set(['a']), updateCounts() {}, document: { getElementById: id => groups[id],
        querySelectorAll: selector => (selector.startsWith('input[id^=') ? Object.values(groups) : rows.filter(row => ['value', 'data-group'].every((name, i) =>
            !selector.includes(`[${name}=`) || selector.includes(`[${name}="${i ? row.dataset.group : row.value}"]`)))) } });
    vm.runInContext(fragment('        function selectModified()', '        function toggleGroup(') + fragment('        function updateGroupCheckbox(', '        function selectAll(') +
        fragment('        function syncDeviceCheckboxes(', '        function getSelectedDevices()'), context);
    context.selectModified();
    assert.deepEqual([rows.map(row => row.checked), Object.values(groups).map(group => group.checked)], [[true, true, false], [true, false]]);
});

test('a deploy says that somebody has generated again since the Diff of this page', async () => {
    // A saw his port in the Diff; B generated for her own; A sent both and nobody said it
    const generated = Object.fromEntries(hosts.map(host => [host, 'aa']));
    const asked = async diffed => (await deployConfirmations([], { needs_generate: false, generated }, diffed))[0].message;
    assert.match(await asked({ h01: 'aa', h02: 'bb', h03: 'cc', other: 'dd' }), /\n\nWARNING: generated again since your Diff, with other content: h02, h03\. Run Diff to see what is sent\.\n\nThis will apply/);
    for (const diffed of [{}, { h01: 'aa' }]) assert.doesNotMatch(await asked(diffed), /generated again/);
});

test('the box of a group goes for a device in all of its groups', () => {
    // [spines] unticked, and the spine stayed ticked in [dc1]: it was deployed
    const boxes = [['spine1', 'spines'], ['spine1', 'dc1'], ['leaf1', 'dc1']].map(([value, group]) => ({ value, dataset: { group }, checked: true }));
    const groups = { 'group-spines': { checked: false }, 'group-dc1': { checked: true } };
    let counted = 0;
    const context = vm.createContext({
        document: { getElementById: id => groups[id], querySelectorAll: query => boxes.filter(box =>
            query.includes(`data-group="${box.dataset.group}"`) || query.includes(`value="${box.value}"`)) },
        updateCounts: () => { counted++; },
    });
    vm.runInContext(fragment('        function toggleGroupDevices(groupId)', '        function selectAll(select)')
        + fragment('        function syncDeviceCheckboxes(hostname, checked)', '        function getSelectedDevices()'), context);
    context.toggleGroupDevices('spines');
    assert.deepEqual(boxes.map(box => box.checked), [false, false, true]);
    assert.equal(groups['group-dc1'].checked, false);
    groups['group-dc1'].checked = true;
    context.toggleGroupDevices('dc1');
    assert.deepEqual(boxes.map(box => box.checked), [true, true, true]);
    assert.equal(groups['group-spines'].checked, true);
    assert.equal(counted, 2);
});

test('the missing/stale advisory states the totals when it truncates the lists', async () => {
    const [advisory, confirmation] = await deployConfirmations([], { needs_generate: true, missing_devices: hosts, stale_devices: hosts.slice(0, 3) });
    assert.equal(advisory.title, 'Generate Recommended');
    assert.equal(advisory.message, 'Generated configs look out of date. Run Generate/Validate first for accurate results.\n' +
        '\nMissing generated config (12):\n' + hosts.slice(0, 10).join('\n') + '\n... and 2 more' +
        '\nStale generated config (3):\nh01\nh02\nh03\n\nDeploy anyway?');
    assert.equal(confirmation.title, 'Confirm Deploy');
});
