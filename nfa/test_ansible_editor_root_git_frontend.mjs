// Fabric Editor with an editor root that is not the Ansible repository root
// (Docker: EDITOR_ROOT=/home/nfa, ANSIBLE_DIR=/home/nfa/ansible). The backend
// answers in editor-root paths; the page must not pin the search to a path of
// its own and must mark/filter with the paths the tree shows.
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

function element(path) {
    const names = new Set();
    return { dataset: { path }, style: { display: '' }, names,
        classList: { add: n => names.add(n), remove: n => names.delete(n), toggle: (n, on) => on ? names.add(n) : names.delete(n) } };
}

test('search leaves the search path to the backend', async () => {
    const urls = [], shown = [];
    const context = vm.createContext({
        encodeURIComponent, shown,
        showLoading() {}, showOutput: (text, type) => shown.push([type || '', text]),
        fetch: async url => { urls.push(url); return { json: async () => ({ success: false, error: 'Search path not found' }) }; },
    });
    vm.runInContext(pageFunction('searchInventory'), context);
    await vm.runInContext('searchInventory(" bgp 65001 ")', context);
    await settle();
    assert.deepEqual(urls, ['/ansible-api?action=grep&query=bgp%2065001']);
    assert.deepEqual(shown, [['error', 'Search path not found']]);
});

test('editor-root paths from the backend mark and filter the Docker tree', () => {
    const files = ['ansible/inventory/host_vars/leaf1.yaml', 'ansible/inventory/host_vars/leaf2.yaml', 'ansible/playbooks/site.yaml', 'notes.txt'].map(element);
    const folders = ['ansible', 'ansible/inventory', 'ansible/inventory/host_vars', 'ansible/playbooks'].map(element);
    const counters = { 'host-vars-count': { style: {} }, 'group-vars-count': { style: {} } };
    const context = vm.createContext({
        state: { gitModifiedFiles: ['ansible/inventory/host_vars/leaf1.yaml'] },
        showOutput() {},
        document: {
            querySelectorAll: selector => selector === '.file-item' ? files : selector === '.folder' ? folders : [],
            getElementById: id => counters[id] || null,
        },
    });
    vm.runInContext('let activeFileFilter = null;\n' + ['markGitModifiedFiles', 'filterToHostVars', 'applyFileFilter',
        'resetFileFilter', 'updateFilterHighlight'].map(pageFunction).join('\n'), context);
    vm.runInContext('markGitModifiedFiles()', context);
    assert.deepEqual(files.filter(f => f.names.has('git-modified')).map(f => f.dataset.path), ['ansible/inventory/host_vars/leaf1.yaml']);
    assert.deepEqual(folders.filter(f => f.names.has('has-git-modified')).map(f => f.dataset.path),
        ['ansible', 'ansible/inventory', 'ansible/inventory/host_vars']);
    vm.runInContext('filterToHostVars()', context);
    assert.deepEqual(files.filter(f => f.style.display !== 'none').map(f => f.dataset.path), ['ansible/inventory/host_vars/leaf1.yaml']);
});

test('Reset File sends the path of the open tab', async () => {
    const calls = [];
    let confirmed;
    const context = vm.createContext({
        state: { currentFile: 'ansible/inventory/host_vars/leaf1.yaml' },
        escapeHtml: text => text, showLoading() {}, showOutput() {}, loadGitModifiedFiles() {},
        reloadFile: async () => {},
        showConfirmModal: (title, message, onConfirm) => { confirmed = onConfirm; },
        apiCall: async (...args) => { calls.push(args); return { success: true }; },
    });
    vm.runInContext(pageFunction('confirmResetFile'), context);
    await vm.runInContext('confirmResetFile()', context);
    await confirmed();
    assert.deepEqual(JSON.parse(JSON.stringify(calls)),
        [['git-reset-file', { file: 'ansible/inventory/host_vars/leaf1.yaml' }]]);
});
