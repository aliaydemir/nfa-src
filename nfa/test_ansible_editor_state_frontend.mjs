// Fabric Editor tab state: what the page reports after Save, Reload, Delete,
// Rename and Reset All has to match what is on disk. The page functions are
// sliced out of html/fabric-editor.html and run with stubs for the backend.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/fabric-editor.html', import.meta.url), 'utf8');

function pageFunction(name) {
    const match = page.match(new RegExp('(async )?function ' + name + '\\('));
    assert.ok(match, 'function not found: ' + name);
    let depth = 0, end = page.indexOf('{', page.indexOf(')', match.index));
    for (; end < page.length; end++) {
        if (page[end] === '{') depth++;
        else if (page[end] === '}' && --depth === 0) break;
    }
    return page.slice(match.index, end + 1);
}
const settle = () => new Promise(resolve => setImmediate(resolve));
const plain = value => JSON.parse(JSON.stringify(value));

// A page context with one function under test. `shown` collects showOutput
// calls as [type, text]; a pending fetch is answered with respond().
function editor(functionName, overrides = {}) {
    const shown = [], requests = [], editorValues = [];
    let respond;
    const element = { style: {}, innerHTML: '' };
    const context = vm.createContext({
        encodeURIComponent, JSON, Object, Promise, setTimeout: () => 0,
        state: { files: {}, currentFile: null, editor: { setValue: value => editorValues.push(value) } },
        document: { getElementById: () => element },
        showOutput: (text, type = '') => shown.push([type, text]),
        showLoading() {}, updateUI() {}, loadGitModifiedFiles() {}, validateCurrentFile: () => true,
        validateYaml: () => ({ valid: true }), escapeHtml: text => text,
        loadFileTree: async () => {},
        confirmAsync: async () => true,
        fetch: (url, options) => {
            requests.push({ url, method: options.method, body: JSON.parse(options.body) });
            return new Promise(resolve => { respond = result => resolve({ json: async () => result }); });
        },
        ...overrides,
    });
    vm.runInContext(pageFunction(functionName), context);
    return { context, state: context.state, shown, requests, editorValues, respond: result => respond(result),
        run: () => vm.runInContext(functionName + '(' + (overrides.argument || '') + ')', context) };
}

function openTab(page, path, tab) {
    page.state.files[path] = tab;
    page.state.currentFile = path;
    return tab;
}

test('Save keeps the tab dirty when the buffer changed while the request was in flight', async () => {
    const page = editor('saveCurrentFile');
    const tab = openTab(page, 'host_vars/leaf1.yaml',
        { content: 'bgp_asn: 65001\n', originalContent: 'bgp_asn: 65000\n', revision: 'r0', isNew: false, modified: true });
    const saving = page.run();
    await settle();
    tab.content = 'bgp_asn: 650019\n';          // typed during the request
    page.respond({ success: true, revision: 'r1' });
    await saving;

    assert.deepEqual(page.requests[0].body, { content: 'bgp_asn: 65001\n', expected_revision: 'r0' });
    assert.equal(tab.originalContent, 'bgp_asn: 65001\n');
    assert.equal(tab.modified, true);
    assert.equal(tab.revision, 'r1');
    assert.deepEqual(page.shown.at(-1),
        ['info', 'Saved: host_vars/leaf1.yaml (changes typed while saving are not saved yet - save again)']);

    // The next Save sends the newer buffer against the revision just written
    const again = page.run();
    await settle();
    page.respond({ success: true, revision: 'r2' });
    await again;
    assert.deepEqual(page.requests[1].body, { content: 'bgp_asn: 650019\n', expected_revision: 'r1' });
    assert.equal(tab.modified, false);
    assert.deepEqual(page.shown.at(-1), ['success', 'Saved: host_vars/leaf1.yaml']);
});

test('Save reports the file that was saved, not the tab that is open afterwards', async () => {
    const page = editor('saveCurrentFile');
    const other = { content: 'b: 1\n', originalContent: 'b: 1\n', revision: 'rb', isNew: false, modified: false };
    page.state.files['b.yaml'] = other;
    const tab = openTab(page, 'a.yaml', { content: 'a: 2\n', originalContent: 'a: 1\n', revision: 'ra', isNew: false, modified: true });
    const saving = page.run();
    await settle();
    page.state.currentFile = 'b.yaml';          // tab switch during the request
    page.respond({ success: true, revision: 'ra2' });
    await saving;

    assert.equal(page.requests[0].url, '/ansible-api?action=write&file=a.yaml');
    assert.deepEqual(page.shown.at(-1), ['success', 'Saved: a.yaml']);
    assert.deepEqual([tab.modified, tab.revision], [false, 'ra2']);
    assert.deepEqual(plain(other), { content: 'b: 1\n', originalContent: 'b: 1\n', revision: 'rb', isNew: false, modified: false });
});

test('Save All keeps a tab dirty when its buffer changed while it was being saved', async () => {
    const page = editor('saveAllFiles');
    const tab = openTab(page, 'x.yaml', { content: 'bgp_asn: 65001\n', originalContent: 'bgp_asn: 65000\n', revision: 'r0', isNew: false, modified: true });
    const saving = page.run();
    await settle();
    tab.content = 'bgp_asn: 650019\n';
    page.respond({ success: true, revision: 'r1' });
    await saving;

    assert.equal(page.requests[0].body.content, 'bgp_asn: 65001\n');
    assert.deepEqual([tab.originalContent, tab.modified, tab.revision], ['bgp_asn: 65001\n', true, 'r1']);
    assert.deepEqual(page.shown.at(-1), ['success', 'Saved 1/1 files']);
});

test('Reload carries out a confirmed discard even when the file on disk did not change', async () => {
    const calls = [];
    const page = editor('reloadFile', { argument: '"x.yaml"',
        apiCall: async (...args) => { calls.push(args); return { success: true, content: 'a: 1\n', revision: 'r1' }; } });
    openTab(page, 'x.yaml', { content: 'a: 2\n', originalContent: 'a: 1\n', revision: 'r1', isNew: false, modified: true });
    await page.run();

    assert.deepEqual(plain(calls), [['read', { file: 'x.yaml' }]]);
    assert.deepEqual(plain(page.state.files['x.yaml']),
        { content: 'a: 1\n', originalContent: 'a: 1\n', revision: 'r1', isNew: false, modified: false, valid: true });
    assert.deepEqual(page.editorValues, ['a: 1\n']);
    assert.deepEqual(page.shown.at(-1), ['success', 'File reloaded: x.yaml']);
});

test('Reload leaves the tab alone when the discard is declined', async () => {
    const calls = [];
    const page = editor('reloadFile', { argument: '"x.yaml"', confirmAsync: async () => false,
        apiCall: async (...args) => { calls.push(args); return { success: true, content: 'a: 1\n', revision: 'r1' }; } });
    const tab = openTab(page, 'x.yaml', { content: 'a: 2\n', originalContent: 'a: 1\n', revision: 'r1', isNew: false, modified: true });
    await page.run();

    assert.deepEqual(calls, []);
    assert.deepEqual([tab.content, tab.modified], ['a: 2\n', true]);
    assert.deepEqual(page.editorValues, []);
});

test('Reload of an unmodified tab with the same content on disk changes nothing', async () => {
    const page = editor('reloadFile', { argument: '"x.yaml"',
        apiCall: async () => ({ success: true, content: 'a: 1\n', revision: 'r2' }) });
    const tab = openTab(page, 'x.yaml', { content: 'a: 1\n', originalContent: 'a: 1\n', revision: 'r1', isNew: false, modified: false });
    await page.run();

    assert.deepEqual(page.shown.at(-1), ['info', 'File unchanged']);
    assert.deepEqual(page.editorValues, []);
    assert.equal(tab.revision, 'r2');
});

test('Delete removes an existing empty file from disk', async () => {
    const calls = [];
    const page = editor('deleteCurrentFile', { apiCall: async (...args) => { calls.push(args); return { success: true }; } });
    openTab(page, 'group_vars/empty.yaml', { content: '', originalContent: '', revision: 'r0', isNew: false, modified: false });
    await page.run();

    assert.deepEqual(plain(calls), [['delete', { file: 'group_vars/empty.yaml', expected_revision: 'r0' }]]);
    assert.deepEqual(page.shown.at(-1), ['success', 'File deleted successfully']);
    assert.deepEqual(Object.keys(page.state.files), []);
});

test('Delete of a file that somebody changed meanwhile says how to go on, and keeps the tab', async () => {
    const page = editor('deleteCurrentFile', { apiCall: async () => ({ success: false, conflict: true, error: 'File was modified on disk' }) });
    openTab(page, 'group_vars/leaf.yaml', { content: 'a: 1', originalContent: 'a: 1', revision: 'r0', isNew: false, modified: false });
    await page.run();
    assert.deepEqual(page.shown.at(-1), ['error', 'Not deleted: leaf.yaml was changed on disk since it was opened. Double-click the tab to reload it, then delete it again.']);
    assert.deepEqual(Object.keys(page.state.files), ['group_vars/leaf.yaml']);
});

test('Delete of a tab that was never saved only closes the tab', async () => {
    const calls = [];
    const page = editor('deleteCurrentFile', { apiCall: async (...args) => { calls.push(args); return { success: true }; } });
    openTab(page, 'new-file.yaml', { content: '# new-file.yaml\n\n', originalContent: '', revision: '', isNew: true, modified: true });
    await page.run();

    assert.deepEqual(calls, []);
    assert.deepEqual(page.shown.at(-1), ['success', 'New file discarded']);
    assert.deepEqual(Object.keys(page.state.files), []);
});

// Rename: read (revision check), write of the new file, delete of the old one.
function rename(answers, tab) {
    const calls = [];
    const page = editor('renameCurrentFile', {
        promptAsync: async () => 'b.yaml',
        apiCall: async (action, data) => { calls.push([action, data]); return answers[action]; },
        fetch: async (url, options) => {
            calls.push(['write', url, JSON.parse(options.body)]);
            return { json: async () => answers.write || { success: true, revision: 'r-new' } };
        },
    });
    openTab(page, 'd/a.yaml', tab || { content: 'a: 2\n', originalContent: 'a: 1\n', revision: 'r0', isNew: false, modified: true });
    return { page, calls };
}

test('Rename is cancelled before any write when the old file changed on disk', async () => {
    const { page, calls } = rename({ read: { success: true, content: 'a: 1\nb: 2\n', revision: 'r9' } });
    await page.run();

    assert.deepEqual(plain(calls), [['read', { file: 'd/a.yaml' }]]);
    assert.deepEqual(page.shown.at(-1), ['error',
        'Rename cancelled: a.yaml was changed on disk since it was opened. Double-click the tab to reload it, then rename again.']);
    assert.deepEqual(Object.keys(page.state.files), ['d/a.yaml']);
    assert.equal(page.state.currentFile, 'd/a.yaml');
});

test('Rename is cancelled when the old file cannot be read again', async () => {
    const { page, calls } = rename({ read: { success: false, error: 'File not found' } });
    await page.run();

    assert.equal(calls.length, 1);
    assert.deepEqual(page.shown.at(-1), ['error', 'Rename cancelled: could not re-read a.yaml: File not found']);
    assert.deepEqual(Object.keys(page.state.files), ['d/a.yaml']);
});

test('Rename copies the buffer and deletes the old file only at the revision it read', async () => {
    const { page, calls } = rename({ read: { success: true, content: 'a: 1\n', revision: 'r0' }, delete: { success: true } });
    await page.run();

    assert.deepEqual(plain(calls), [
        ['read', { file: 'd/a.yaml' }],
        // page_api: the backend creates a file only for a page that deletes with POST
        ['write', '/ansible-api?action=write&file=d%2Fb.yaml', { content: 'a: 2\n', create_only: true, renamed_from: 'd/a.yaml', page_api: 2 }],
        ['delete', { file: 'd/a.yaml', expected_revision: 'r0' }],
    ]);
    assert.deepEqual(page.shown.at(-1), ['success', 'Renamed: a.yaml → b.yaml']);
    assert.deepEqual(plain(page.state.files), { 'd/b.yaml':
        { content: 'a: 2\n', originalContent: 'a: 2\n', revision: 'r-new', isNew: false, modified: false, valid: true } });
    assert.equal(page.state.currentFile, 'd/b.yaml');
});

test('Rename does not report success when the old file could not be deleted', async () => {
    const { page, calls } = rename({ read: { success: true, content: 'a: 1\n', revision: 'r0' },
        delete: { success: false, conflict: true, error: 'File was modified on disk since it was opened. Reload to review external changes first.' } });
    await page.run();

    assert.equal(calls.length, 3);
    assert.deepEqual(page.shown.at(-1), ['error', 'Copied to b.yaml, but a.yaml was NOT deleted: ' +
        'File was modified on disk since it was opened. Reload to review external changes first. Both files now exist.']);
    assert.ok(!page.shown.some(([type]) => type === 'success'));
});

test('Rename stops when the new name cannot be written', async () => {
    const { page, calls } = rename({ read: { success: true, content: 'a: 1\n', revision: 'r0' },
        write: { success: false, error: 'Path is a directory, not a file' } });
    await page.run();

    assert.deepEqual(calls.map(call => call[0]), ['read', 'write']);
    assert.deepEqual(page.shown.at(-1), ['error', 'Error creating new file: Path is a directory, not a file']);
    assert.deepEqual(Object.keys(page.state.files), ['d/a.yaml']);
});

test('Rename of a tab that was never saved only writes the new file', async () => {
    const { page, calls } = rename({}, { content: '# a.yaml\n\n', originalContent: '', revision: '', isNew: true, modified: true });
    await page.run();

    assert.deepEqual(calls.map(call => call[0]), ['write']);
    assert.deepEqual(page.shown.at(-1), ['success', 'Renamed: a.yaml → b.yaml']);
});

// Reset All runs from the confirmation dialog's callback.
async function resetAll(result) {
    const order = [];
    let message, confirmed;
    const page = editor('gitReset', {
        showConfirmModal: (title, text, onConfirm) => { message = text; confirmed = onConfirm; },
        apiCall: async action => { order.push(action); return result; },
        loadFileTree: async () => { order.push('loadFileTree'); },
        reloadFile: async path => { order.push('reloadFile ' + path); page.shown.push(['success', 'File reloaded: a.yaml']); },
        // Reset All also reads the other open tabs again; these tests open only one
        syncOpenTabsWithDisk: async () => ({ note: '', warn: false }),
    });
    openTab(page, 'a.yaml', { content: 'a: 2\n', originalContent: 'a: 2\n', revision: 'r0', isNew: false, modified: false });
    await page.run();
    await confirmed();
    return { page, order, message };
}

test('Reset All says what it keeps and shows the kept files last', async () => {
    const output = 'Changes to committed files have been discarded.\n1 new file(s) that were never committed were kept:\n  new.yaml\nDelete them in the editor if they are not wanted (a file the editor does not show has to be removed from a shell).';
    const { page, order, message } = await resetAll({ success: true, untracked: ['new.yaml'], output });

    assert.equal(message, 'Discard <strong>ALL uncommitted changes</strong> to committed files?<br><br>' +
        'New files that were never committed are kept and listed afterwards.<br><br>This action cannot be undone!');
    assert.deepEqual(order, ['git-reset', 'loadFileTree', 'reloadFile a.yaml']);
    assert.deepEqual(page.shown.at(-1), ['info', output]);
});

test('Reset All without kept files shows the plain result', async () => {
    const { page } = await resetAll({ success: true, output: 'All uncommitted changes have been discarded.' });
    assert.deepEqual(page.shown.at(-1), ['', 'All uncommitted changes have been discarded.']);
});

test('Reset All shows a failure and reloads nothing', async () => {
    const { page, order } = await resetAll({ success: false, error: 'Failed to reset: fatal: not a git repository' });
    assert.deepEqual(order, ['git-reset']);
    assert.deepEqual(page.shown, [['error', 'Failed to reset: fatal: not a git repository']]);
});
