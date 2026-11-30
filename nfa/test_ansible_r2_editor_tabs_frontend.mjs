// Fabric Editor tabs after actions that change files behind them or that end
// without a clear result: Reset All and Pull, Save All with refused writes,
// Commit & Push with a failed push, New File before any file was opened, and
// the tab shown after a Delete. The page functions are sliced out of
// html/fabric-editor.html and run with stubs for the backend.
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
// calls as [type, text].
function editor(functionName, overrides = {}) {
    const shown = [], editorValues = [];
    const element = { style: {}, innerHTML: '' };
    const context = vm.createContext({
        Date, encodeURIComponent, JSON, Map, Object, Promise, console: { error() {} }, setTimeout: () => 0,
        state: { files: {}, currentFile: null, editor: { setValue: value => editorValues.push(value), setScrollTop() {} } },
        document: { getElementById: () => element },
        showOutput: (text, type = '') => shown.push([type, text]),
        showLoading() {}, updateUI() {}, loadGitModifiedFiles() {}, validateCurrentFile: () => true,
        validateYaml: () => ({ valid: true }), escapeHtml: text => text,
        loadFileTree: async () => {},
        confirmAsync: async () => true,
        ...overrides,
    });
    vm.runInContext(pageFunction(functionName), context);
    return { context, state: context.state, shown, editorValues, run: () => vm.runInContext(functionName + '()', context) };
}

function openTab(page, path, tab) {
    page.state.files[path] = tab;
    page.state.currentFile = path;
    return tab;
}

// --- Reset All and Pull: afterwards every tab either shows what is on disk or
// --- is named as not reloaded.
function withOpenTabs(functionName, result, disk) {
    const reads = [];
    let confirmed;
    const page = editor(functionName, {
        showConfirmModal: (title, text, onConfirm) => { confirmed = onConfirm; },
        apiCall: async (action, data) => {
            if (action !== 'read') return result;
            reads.push(data.file);
            return data.file in disk
                ? { success: true, content: disk[data.file], revision: 'rev:' + disk[data.file] }
                : { success: false, error: 'File not found' };
        },
        reloadFile: async () => {},
    });
    vm.runInContext(pageFunction('syncOpenTabsWithDisk'), page.context);
    const clean = text => ({ content: text, originalContent: text, revision: 'rev:' + text, isNew: false, modified: false });
    return { page, reads, clean, finish: async () => { await page.run(); if (confirmed) await confirmed(); } };
}

test('Reset All reloads the other open tabs that have no unsaved edits', async () => {
    const t = withOpenTabs('gitReset', { success: true, output: 'All uncommitted changes have been discarded.' },
        { 'a.yaml': 'a: 1\n', 'b.yaml': 'b: 1\n', 'c.yaml': 'c: 1\n' });
    t.page.state.files['b.yaml'] = t.clean('b: 1\n# saved, then discarded by the reset\n');
    t.page.state.files['c.yaml'] = t.clean('c: 1\n');
    openTab(t.page, 'a.yaml', t.clean('a: 1\n'));
    await t.finish();

    assert.deepEqual(plain(t.page.state.files['b.yaml']),
        { content: 'b: 1\n', originalContent: 'b: 1\n', revision: 'rev:b: 1\n', isNew: false, modified: false, valid: true });
    assert.deepEqual(t.page.editorValues, []);       // b.yaml is not the tab on screen
    assert.deepEqual(t.page.shown.at(-1),
        ['', 'All uncommitted changes have been discarded.\nOpen tabs reloaded from disk: b.yaml']);
});

test('Reset All leaves a tab with unsaved edits alone and says that it differs from disk', async () => {
    const t = withOpenTabs('gitReset', { success: true, output: 'All uncommitted changes have been discarded.' },
        { 'a.yaml': 'a: 1\n', 'b.yaml': 'b: 1\n' });
    t.page.state.files['b.yaml'] = { content: 'b: 2\n# typing\n', originalContent: 'b: 2\n', revision: 'rev:b: 2\n', isNew: false, modified: true };
    openTab(t.page, 'a.yaml', t.clean('a: 1\n'));
    await t.finish();

    assert.deepEqual(plain(t.page.state.files['b.yaml']),
        { content: 'b: 2\n# typing\n', originalContent: 'b: 2\n', revision: 'rev:b: 2\n', isNew: false, modified: true });
    assert.deepEqual(t.page.shown.at(-1), ['info', 'All uncommitted changes have been discarded.' +
        '\nChanged on disk but NOT reloaded, because the tab has unsaved edits: b.yaml' +
        '\nSaving such a tab is refused. Double-click the tab to reload it (this discards the unsaved edits).']);
});

test('Reset All keeps the list of kept files in front of the note about the tabs', async () => {
    const output = 'Changes to committed files have been discarded.\n1 new file(s) that were never committed were kept:\n  new.yaml\nDelete them in the editor if they are not wanted (a file the editor does not show has to be removed from a shell).';
    const t = withOpenTabs('gitReset', { success: true, untracked: ['new.yaml'], output }, { 'a.yaml': 'a: 1\n', 'b.yaml': 'b: 1\n' });
    t.page.state.files['b.yaml'] = t.clean('b: 2\n');
    openTab(t.page, 'a.yaml', t.clean('a: 1\n'));
    await t.finish();

    assert.deepEqual(t.page.shown.at(-1), ['info', output + '\nOpen tabs reloaded from disk: b.yaml']);
});

test('Pull reloads the open tabs, the one on screen included', async () => {
    const t = withOpenTabs('gitPull', { success: true, output: 'Fast-forward' },
        { 'a.yaml': 'a: 1\n# pulled\n', 'b.yaml': 'b: 1\n# pulled\n', 'c.yaml': 'c: 1\n' });
    t.page.state.files['b.yaml'] = t.clean('b: 1\n');
    const unchanged = t.page.state.files['c.yaml'] = { ...t.clean('c: 1\n'), revision: 'stale' };
    openTab(t.page, 'a.yaml', t.clean('a: 1\n'));
    await t.finish();

    assert.deepEqual(t.reads, ['b.yaml', 'c.yaml', 'a.yaml']);
    assert.equal(t.page.state.files['a.yaml'].content, 'a: 1\n# pulled\n');
    assert.equal(t.page.state.files['a.yaml'].revision, 'rev:a: 1\n# pulled\n');
    assert.equal(t.page.state.files['b.yaml'].originalContent, 'b: 1\n# pulled\n');
    // Same content on disk: only the revision is brought up to date
    assert.deepEqual(plain(unchanged),
        { content: 'c: 1\n', originalContent: 'c: 1\n', revision: 'rev:c: 1\n', isNew: false, modified: false });
    assert.deepEqual(t.page.editorValues, ['a: 1\n# pulled\n']);
    assert.deepEqual(t.page.shown, [['success', 'Fast-forward\nOpen tabs reloaded from disk: b.yaml, a.yaml']]);
});

test('Pull names an open tab whose file is gone and does not read a tab that was never saved', async () => {
    const t = withOpenTabs('gitPull', { success: true, output: 'Fast-forward' }, { 'a.yaml': 'a: 1\n' });
    t.page.state.files['gone.yaml'] = t.clean('x: 1\n');
    t.page.state.files['new.yaml'] = { content: 'n: 1\n', originalContent: '', revision: '', isNew: true, modified: true };
    openTab(t.page, 'a.yaml', t.clean('a: 1\n'));
    await t.finish();

    assert.deepEqual(t.reads, ['gone.yaml', 'a.yaml']);
    assert.equal(t.page.state.files['gone.yaml'].content, 'x: 1\n');
    assert.deepEqual(t.page.shown.at(-1),
        ['info', 'Fast-forward\nCould not be read again, tab left as it was: gone.yaml']);
});

test('Pull with no open tab shows the plain result', async () => {
    const t = withOpenTabs('gitPull', { success: true, output: 'Already up to date.' }, {});
    await t.finish();
    assert.deepEqual(t.reads, []);
    assert.deepEqual(t.page.shown, [['success', 'Already up to date.']]);
});

test('A failed Pull reads no tab', async () => {
    const t = withOpenTabs('gitPull', { success: false, output: 'Pull stopped: ...', error: 'Git pull failed' }, { 'a.yaml': 'changed\n' });
    openTab(t.page, 'a.yaml', t.clean('a: 1\n'));
    await t.finish();
    assert.deepEqual(t.reads, []);
    assert.deepEqual(t.page.shown, [['error', 'Pull stopped: ...']]);
});

test('a tab closed while it was being read again is skipped', async () => {
    const page = editor('syncOpenTabsWithDisk', {
        apiCall: async () => { delete page.state.files['a.yaml']; return { success: true, content: 'a: 9\n', revision: 'r9' }; },
    });
    page.state.files['a.yaml'] = { content: 'a: 1\n', originalContent: 'a: 1\n', revision: 'r0', isNew: false, modified: false };
    assert.deepEqual(plain(await page.run()), { note: '', warn: false });
    assert.deepEqual(page.state.files, {});
});

// --- Save All: every write that was not saved is named with the backend's reason.
async function saveAll(answers) {
    const page = editor('saveAllFiles', {
        fetch: async () => {
            const answer = answers.shift();
            if (answer instanceof Error) throw answer;
            return { json: async () => answer };
        },
    });
    for (const name of ['a', 'b']) {
        page.state.files[name + '.yaml'] =
            { content: name + ': 2\n', originalContent: name + ': 1\n', revision: 'r0', isNew: false, modified: true };
    }
    await page.run();
    return { shown: page.shown.at(-1), modified: ['a.yaml', 'b.yaml'].map(path => page.state.files[path].modified) };
}
const LOCKED = { success: false, locked: true,
    error: 'Another config edit, deploy, diff, or generate is already running. Try again shortly.' };

test('Save All shows why nothing was saved, once for all files with the same reason', async () => {
    const result = await saveAll([LOCKED, LOCKED]);
    assert.deepEqual(result.shown, ['error', 'Saved 0/2 files\nNot saved: a.yaml, b.yaml - ' +
        'Another config edit, deploy, diff, or generate is already running. Try again shortly.']);
    assert.deepEqual(result.modified, [true, true]);
});

test('Save All names the file that was not saved next to the ones that were', async () => {
    const result = await saveAll([{ success: true, revision: 'r1' }, { success: false, error: 'Path is a directory, not a file' }]);
    assert.deepEqual(result.shown, ['error', 'Saved 1/2 files\nNot saved: b.yaml - Path is a directory, not a file']);
    assert.deepEqual(result.modified, [false, true]);
});

test('Save All reports a request that failed altogether', async () => {
    const result = await saveAll([new Error('Unexpected token < in JSON at position 0'), { success: true, revision: 'r1' }]);
    assert.deepEqual(result.shown,
        ['error', 'Saved 1/2 files\nNot saved: a.yaml - Unexpected token < in JSON at position 0']);
});

test('Save All shows a conflict and another refusal together', async () => {
    const result = await saveAll([{ success: false, conflict: true, error: 'x' }, { success: false, error: 'Session expired' }]);
    assert.deepEqual(result.shown, ['error', 'Saved 0/2 files (1 conflict(s): a.yaml; reload conflicted tab(s) before saving)' +
        '\nNot saved: b.yaml - Session expired']);
});

test('Save All keeps its texts for a conflict alone and for full success', async () => {
    const conflict = await saveAll([{ success: false, conflict: true, error: 'x' }, { success: true, revision: 'r1' }]);
    assert.deepEqual(conflict.shown,
        ['error', 'Saved 1/2 files (1 conflict(s): a.yaml; reload conflicted tab(s) before saving)']);

    const saved = await saveAll([{ success: true, revision: 'r1' }, { success: true, revision: 'r1' }]);
    assert.deepEqual(saved.shown, ['success', 'Saved 2/2 files']);
});

// --- Commit & Push: the git-modified markers are read again after every
// --- attempt, because the commit can have succeeded when the push failed.
async function commitPush(answer) {
    let refreshes = 0;
    const page = editor('gitCommitPush', {
        loadGitModifiedFiles: () => { refreshes++; },
        fetch: async () => { if (answer instanceof Error) throw answer; return { json: async () => answer }; },
    });
    await page.run();
    await settle();
    return { shown: page.shown, refreshes };
}

test('the markers are read again when the commit succeeded and the push failed', async () => {
    const output = '[main 73ae0ed] Update\n 2 files changed\nfatal: No configured push destination.\n';
    const result = await commitPush({ success: false, output, error: 'Push failed' });
    assert.deepEqual(result.shown, [['error', output]]);
    assert.equal(result.refreshes, 1);
});

test('the markers are read again when the request itself failed', async () => {
    const result = await commitPush(new Error('Unexpected token < in JSON'));
    assert.deepEqual(result.shown, [['error', 'Error: Unexpected token < in JSON']]);
    assert.equal(result.refreshes, 1);
});

test('the markers are read once after a successful commit and push', async () => {
    const result = await commitPush({ success: true, output: '[main 1a2b3c4] Update\n' });
    assert.deepEqual(result.shown, [['success', '[main 1a2b3c4] Update\n']]);
    assert.equal(result.refreshes, 1);
});

// --- New File before any file was opened: the editor does not exist yet.
function newFilePage(answer, lastFolder) {
    const calls = [];
    const page = editor('createNewFile', {
        state: { files: {}, currentFile: null, lastFolder, editor: null },
        updateUI: () => calls.push('updateUI'),
        promptAsync: async () => answer,
        ensureMonacoLoaded: async () => {
            calls.push('load');
            page.state.editor = { setValue: value => calls.push(['setValue', value]), setScrollTop() {} };
        },
    });
    return { ...page, calls };
}

test('New File as the first action loads the editor and opens the new tab', async () => {
    const page = newFilePage('leaf-new.yaml', 'inventory/host_vars');
    await page.run();

    const path = 'inventory/host_vars/leaf-new.yaml';
    assert.deepEqual(page.calls, ['load', ['setValue', '# leaf-new.yaml\n\n'], 'updateUI']);
    assert.equal(page.state.currentFile, path);
    assert.deepEqual(plain(page.state.files[path]),
        { content: '# leaf-new.yaml\n\n', originalContent: '', revision: '', isNew: true, modified: true, valid: true });
    assert.deepEqual(page.shown, [['success', 'New file: ' + path + ' | Press Save to create']]);
});

test('A cancelled New File changes nothing and does not load the editor', async () => {
    const page = newFilePage(null, '');
    await page.run();

    assert.deepEqual(page.calls, []);
    assert.deepEqual(plain(page.state), { files: {}, currentFile: null, lastFolder: '', editor: null });
    assert.deepEqual(page.shown, []);
});

// --- The tab shown after a Delete: the placeholder that Delete put up must
// --- not stay in front of the editor.
test('switching to a remaining tab hides the placeholder and shows the editor', () => {
    const elements = { 'no-file-message': { style: { display: 'flex' } }, 'editor-container': { style: { display: 'none' } } };
    const page = editor('switchToFile', {
        document: { getElementById: id => elements[id] },
        monaco: { editor: { setModelLanguage() {} } },
        detectLanguageForFile: () => 'yaml',
        showMarkdownPreviewOnly() {}, hideMarkdownPreview() {},
    });
    page.state.editor.getModel = () => ({});
    page.state.files['a.yaml'] = { content: 'a: 1\n', originalContent: 'a: 1\n', revision: 'r0', isNew: false, modified: false };
    page.context.switchToFile('a.yaml');

    assert.equal(elements['no-file-message'].style.display, 'none');
    assert.equal(elements['editor-container'].style.display, 'block');
    assert.equal(page.state.currentFile, 'a.yaml');
    assert.deepEqual(page.editorValues, ['a: 1\n']);
});
