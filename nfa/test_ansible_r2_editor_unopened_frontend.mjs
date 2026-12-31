// Fabric Editor and files it refuses to open (not UTF-8 text: an image, a
// Latin-1 file). Such a file gets no tab, but it stays selected so that Delete
// and Reset File can still act on it; nothing can save or rename it. The page
// functions are sliced out of html/fabric-editor.html and run with stubs.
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
const plain = value => JSON.parse(JSON.stringify(value));

const REFUSAL = 'File is not valid UTF-8 text and cannot be opened in the editor (saving it would corrupt it)';
const PICTURE = 'inventory/host_vars/photo.png';
const LEAF = 'inventory/host_vars/leaf-b.yaml';

// Elements by id, limited to the ids the page really has.
function elements() {
    const byId = {};
    return id => {
        assert.ok(page.includes('id="' + id + '"'), 'the page has no element with id ' + id);
        return byId[id] || (byId[id] = { id, style: {}, innerHTML: '', disabled: false, children: [],
            appendChild(child) { this.children.push(child); } });
    };
}

// A page context with the named functions. `shown` collects showOutput calls
// as [type, text], `calls` the backend requests and the stubbed page functions.
function editor(functionNames, overrides = {}) {
    const shown = [], calls = [], editorValues = [];
    const context = vm.createContext({
        JSON, Object, Promise,
        openFileToken: 0,
        state: { files: {}, currentFile: null, unopened: null, lastFolder: '',
            editor: { setValue: value => editorValues.push(value), getValue: () => editorValues.at(-1) || '',
                setScrollTop() {}, getModel: () => ({}) } },
        document: { getElementById: elements() },
        monaco: { editor: { setModelLanguage() {} } },
        detectLanguageForFile: () => 'yaml',
        showOutput: (text, type = '') => shown.push([type, text]),
        showLoading() {}, validateCurrentFile: () => true, escapeHtml: text => text,
        updateUI: () => calls.push(['updateUI']),
        loadGitModifiedFiles: () => calls.push(['loadGitModifiedFiles']),
        loadFileTree: async () => { calls.push(['loadFileTree']); },
        ensureMonacoLoaded: async () => {},
        showMarkdownPreviewOnly() {}, hideMarkdownPreview() {},
        confirmAsync: async () => true,
        ...overrides,
    });
    for (const name of functionNames) vm.runInContext(pageFunction(name), context);
    return { context, state: context.state, shown, calls, editorValues };
}

const tab = text => ({ content: text, originalContent: text, revision: 'r0', isNew: false, modified: false, valid: true });

test('a file that is not text gets no tab and stays selected', async () => {
    const p = editor(['openFile'], {
        apiCall: async (action, data) => { p.calls.push([action, data]); return { success: false, not_text: true, error: REFUSAL }; },
    });
    p.state.files[LEAF] = tab('a: 1\n');
    p.state.currentFile = LEAF;
    await p.context.openFile(PICTURE);

    assert.deepEqual(plain(p.calls), [['read', { file: PICTURE }], ['updateUI']]);
    assert.equal(p.state.unopened, PICTURE);
    assert.equal(p.state.currentFile, LEAF);
    assert.deepEqual(Object.keys(p.state.files), [LEAF]);
    assert.deepEqual(p.editorValues, []);
    assert.deepEqual(p.shown, [['error', 'Error loading file: ' + REFUSAL +
        '\nphoto.png stays selected: Delete and Reset File act on it. It cannot be edited or renamed here.']]);
});

test('any other read failure selects nothing', async () => {
    const p = editor(['openFile'], { apiCall: async () => ({ success: false, error: 'File not found' }) });
    p.state.unopened = PICTURE;                 // left from an earlier click
    await p.context.openFile('inventory/host_vars/gone.yaml');

    assert.equal(p.state.unopened, null);
    assert.deepEqual(p.shown, [['error', 'Error loading file: File not found']]);
    assert.deepEqual(Object.keys(p.state.files), []);
});

test('opening a text file, switching to a tab or creating a file ends the selection', async () => {
    const opened = editor(['openFile'], { apiCall: async () => ({ success: true, content: 'a: 1\n', revision: 'r1' }) });
    opened.state.unopened = PICTURE;
    await opened.context.openFile(LEAF);
    assert.deepEqual([opened.state.unopened, opened.state.currentFile], [null, LEAF]);

    const switched = editor(['switchToFile']);
    switched.state.files[LEAF] = tab('a: 1\n');
    switched.state.unopened = PICTURE;
    switched.context.switchToFile(LEAF);
    assert.deepEqual([switched.state.unopened, switched.state.currentFile], [null, LEAF]);

    const created = editor(['createNewFile'], { promptAsync: async () => 'leaf-c.yaml' });
    created.state.unopened = PICTURE;
    await created.context.createNewFile();
    assert.deepEqual([created.state.unopened, created.state.currentFile], [null, 'leaf-c.yaml']);
});

test('Delete acts on the selected file and leaves the open tab and its unsaved edit alone', async () => {
    const confirmations = [];
    const p = editor(['deleteUnopenedFile', 'deleteCurrentFile'], {
        confirmAsync: async (title, text) => { confirmations.push([title, text]); return true; },
        apiCall: async (action, data) => { p.calls.push([action, data]); return { success: true }; },
    });
    const edited = { content: 'a: 2\n', originalContent: 'a: 1\n', revision: 'r0', isNew: false, modified: true, valid: true };
    p.state.files[LEAF] = edited;
    p.state.currentFile = LEAF;
    p.state.unopened = PICTURE;
    await p.context.deleteCurrentFile();

    assert.deepEqual(confirmations,
        [['Delete File', 'Delete <strong>photo.png</strong> from disk?<br><br>This cannot be undone.']]);
    assert.deepEqual(plain(p.calls.filter(call => call.length === 2)), [['delete', { file: PICTURE }]]);
    assert.equal(p.state.unopened, null);
    assert.equal(p.state.currentFile, LEAF);
    assert.equal(p.state.files[LEAF], edited);
    assert.deepEqual(plain(edited),
        { content: 'a: 2\n', originalContent: 'a: 1\n', revision: 'r0', isNew: false, modified: true, valid: true });
    assert.deepEqual(p.editorValues, []);
    assert.deepEqual(p.shown, [['success', 'File deleted successfully']]);

    // With the selection gone, Delete is about the open tab again
    await p.context.deleteCurrentFile();
    assert.deepEqual(confirmations.at(-1),
        ['Delete File', 'Delete <strong>leaf-b.yaml</strong> from disk?<br><br>This cannot be undone.']);
    assert.deepEqual(plain(p.calls.filter(call => call.length === 2).at(-1)), ['delete', { file: LEAF, expected_revision: 'r0' }]);
});

test('a declined or refused Delete keeps the file selected', async () => {
    const declined = editor(['deleteUnopenedFile', 'deleteCurrentFile'], {
        confirmAsync: async () => false,
        apiCall: async (...args) => { declined.calls.push(args); return { success: true }; },
    });
    declined.state.unopened = PICTURE;
    await declined.context.deleteCurrentFile();
    assert.deepEqual(declined.calls, []);
    assert.equal(declined.state.unopened, PICTURE);

    const refused = editor(['deleteUnopenedFile', 'deleteCurrentFile'], {
        apiCall: async () => ({ success: false, locked: true, error: 'Another config edit, deploy, diff, or generate is already running. Try again shortly.' }),
    });
    refused.state.unopened = PICTURE;
    await refused.context.deleteCurrentFile();
    assert.equal(refused.state.unopened, PICTURE);
    assert.deepEqual(refused.shown,
        [['error', 'Another config edit, deploy, diff, or generate is already running. Try again shortly.']]);
});

// Reset File runs from the confirmation dialog's callback.
async function resetFile({ unopened = null, current = null, result = { success: true, output: 'File reset to last commit.' },
    stillNotText = false } = {}) {
    let dialog, confirmed;
    const p = editor(['confirmResetFile'], {
        showConfirmModal: (title, text, onConfirm) => { dialog = [title, text]; confirmed = onConfirm; },
        apiCall: async (action, data) => { p.calls.push([action, data]); return result; },
        openFile: async path => {
            p.calls.push(['openFile', path]);
            p.state.unopened = stillNotText ? path : null;
            if (stillNotText) p.shown.push(['error', 'Error loading file: ' + REFUSAL]);
        },
        reloadFile: async path => { p.calls.push(['reloadFile', path]); },
    });
    p.state.unopened = unopened;
    if (current) {
        p.state.files[current] = tab('a: 1\n');
        p.state.currentFile = current;
    }
    await p.context.confirmResetFile();
    if (confirmed) await confirmed();
    return { ...p, dialog };
}

test('Reset File acts on the selected file and opens it when the committed version is text', async () => {
    const p = await resetFile({ unopened: 'inventory/host_vars/leaf-a.yaml', current: LEAF });

    assert.deepEqual(p.dialog, ['Reset File', 'Are you sure you want to reset <strong>leaf-a.yaml</strong> to the last commit?' +
        '<br><br>All uncommitted changes will be lost!']);
    assert.deepEqual(plain(p.calls), [
        ['git-reset-file', { file: 'inventory/host_vars/leaf-a.yaml' }],
        ['openFile', 'inventory/host_vars/leaf-a.yaml'],
        ['loadGitModifiedFiles'],
    ]);
    assert.deepEqual(p.shown, [['success', '✓ leaf-a.yaml reset to last commit']]);
});

test('Reset File of a file that is still not text says that the reset was done', async () => {
    const p = await resetFile({ unopened: PICTURE, stillNotText: true });

    assert.deepEqual(plain(p.calls), [['git-reset-file', { file: PICTURE }], ['openFile', PICTURE], ['loadGitModifiedFiles']]);
    assert.equal(p.state.unopened, PICTURE);
    assert.deepEqual(p.shown.at(-1),
        ['success', '✓ photo.png reset to last commit. It is still not text, so it is not opened and stays selected.']);
});

test('Reset File shows a refusal for the selected file and opens nothing', async () => {
    const p = await resetFile({ unopened: PICTURE, result: { success: false, error: 'File is not tracked by git (new file)' } });

    assert.deepEqual(plain(p.calls), [['git-reset-file', { file: PICTURE }]]);
    assert.equal(p.state.unopened, PICTURE);
    assert.deepEqual(p.shown, [['error', 'File is not tracked by git (new file)']]);
});

test('Reset File without a selection still resets and reloads the open tab', async () => {
    const p = await resetFile({ current: LEAF });

    assert.deepEqual(plain(p.calls), [['git-reset-file', { file: LEAF }], ['reloadFile', LEAF], ['loadGitModifiedFiles']]);
    assert.deepEqual(p.shown, [['success', '✓ leaf-b.yaml reset to last commit']]);
});

test('Reset File with nothing open and nothing selected asks for a file', async () => {
    const p = await resetFile();
    assert.equal(p.dialog, undefined);
    assert.deepEqual(p.calls, []);
    assert.deepEqual(p.shown, [['error', 'No file is currently open']]);
});

// updateUI: toolbar buttons and the highlighted entry of the file tree.
function toolbar({ unopened = null, current = null } = {}) {
    const treeItem = path => {
        const classes = new Set();
        return { dataset: { path }, classes,
            classList: { add: name => classes.add(name), remove: name => classes.delete(name), contains: name => classes.has(name) } };
    };
    const tree = [treeItem(PICTURE), treeItem(LEAF)];
    const getElementById = elements();
    const p = editor([], {
        document: {
            getElementById,
            querySelectorAll: () => tree,
            createElement: () => ({ querySelector: () => ({ addEventListener() {} }) }),
        },
    });
    // The real updateUI replaces the stub the other tests record with
    vm.runInContext(pageFunction('updateUI'), p.context);
    p.state.unopened = unopened;
    if (current) {
        p.state.files[current] = tab('a: 1\n');
        p.state.currentFile = current;
    }
    p.context.updateUI();
    return {
        deleteDisabled: getElementById('btn-delete').disabled,
        renameDisabled: getElementById('btn-rename').disabled,
        active: tree.filter(item => item.classes.has('active')).map(item => item.dataset.path),
    };
}

test('with a selected file Delete is enabled, Rename is not, and the tree marks that file', () => {
    assert.deepEqual(toolbar({ unopened: PICTURE }), { deleteDisabled: false, renameDisabled: true, active: [PICTURE] });
    assert.deepEqual(toolbar({ unopened: PICTURE, current: LEAF }),
        { deleteDisabled: false, renameDisabled: true, active: [PICTURE] });
});

test('without a selection the buttons follow the open tab as before', () => {
    assert.deepEqual(toolbar({ current: LEAF }), { deleteDisabled: false, renameDisabled: false, active: [LEAF] });
    assert.deepEqual(toolbar(), { deleteDisabled: true, renameDisabled: true, active: [] });
});

test('the placeholder gets its idle text back once the editor is loaded', async () => {
    const placeholder = { innerHTML: '<h2>Fabric Editor</h2><p>Select a file from the left panel</p>' };
    let editorReady;
    const context = vm.createContext({
        Promise, monacoMissing: false, monacoReady: false, monacoLoadPromise: null,
        document: { getElementById: id => { assert.equal(id, 'no-file-message'); return placeholder; } },
        initMonaco: onReady => { editorReady = onReady; },
    });
    vm.runInContext(pageFunction('ensureMonacoLoaded'), context);
    const loading = context.ensureMonacoLoaded();
    assert.match(placeholder.innerHTML, /<h2>Loading Editor\.\.\.<\/h2><p>Please wait<\/p>$/);

    editorReady();
    await loading;
    assert.equal(placeholder.innerHTML, '<h2>Fabric Editor</h2><p>Select a file from the left panel</p>');
});
