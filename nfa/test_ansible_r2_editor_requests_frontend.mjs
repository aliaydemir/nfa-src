// What the Fabric Editor sends to the backend: a file name with a space has
// to arrive as %20 (html/ansible-api.sh decodes only %XX, so a '+' stays a
// literal '+'), and a write that creates a file says that the page deletes
// with POST (the backend refuses to create files for a page that does not).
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

function apiCalls() {
    const requests = [];
    const context = vm.createContext({
        URLSearchParams, encodeURIComponent, JSON,
        fetch: async (url, options = {}) => {
            requests.push([String(url), options.method || 'GET']);
            return { json: async () => ({ success: true }) };
        },
    });
    vm.runInContext(pageFunction('apiCall'), context);
    return { requests, apiCall: context.apiCall };
}

test('apiCall sends a space in a file name as %20 and a plus as %2B', async () => {
    const { requests, apiCall } = apiCalls();
    const file = 'inventory/host_vars/my leaf+77 &x.yaml';
    await apiCall('read', { file });
    await apiCall('delete', { file, expected_revision: 'r0' });
    await apiCall('git-reset-file', { file });

    const encoded = 'inventory%2Fhost_vars%2Fmy%20leaf%2B77%20%26x.yaml';
    assert.deepEqual(requests, [
        ['/ansible-api?action=read&file=' + encoded, 'GET'],
        ['/ansible-api?action=delete&file=' + encoded + '&expected_revision=r0', 'POST'],
        ['/ansible-api?action=git-reset-file&file=' + encoded, 'POST'],
    ]);
    // What the backend does with it: cut at '&', then decode %XX only
    for (const [url] of requests) {
        const raw = url.match(/[?&]file=([^&]*)/)[1];
        assert.ok(!raw.includes('+'), raw);
        assert.equal(decodeURIComponent(raw), file);
    }
});

test('apiCall sends names without a space exactly as before', async () => {
    const { requests, apiCall } = apiCalls();
    await apiCall('read', { file: 'inventory/host_vars/leaf1.yaml' });
    await apiCall('generate', { host: 'leaf1,leaf2' });
    await apiCall('list');
    // A long host list travels in the body; the action stays in the URL
    await apiCall('diff', { host: 'leaf1,'.repeat(400) });

    assert.deepEqual(requests, [
        ['/ansible-api?action=read&file=inventory%2Fhost_vars%2Fleaf1.yaml', 'GET'],
        ['/ansible-api?action=generate&host=leaf1%2Cleaf2', 'POST'],
        ['/ansible-api?action=list', 'GET'],
        ['/ansible-api?action=diff', 'POST'],
    ]);
});

// The body of the write that Save and Save All send for a tab.
async function writeBody(functionName, tab) {
    const bodies = [];
    const context = vm.createContext({
        encodeURIComponent, JSON, Map, Object, Promise, console: { error() {} }, setTimeout: () => 0,
        state: { files: { 'leaf-new.yaml': tab }, currentFile: 'leaf-new.yaml' },
        showOutput() {}, showLoading() {}, updateUI() {}, loadGitModifiedFiles() {},
        validateCurrentFile: () => true, validateYaml: () => ({ valid: true }),
        loadFileTree: async () => {},
        fetch: async (url, options) => {
            bodies.push(JSON.parse(options.body));
            return { json: async () => ({ success: true, revision: 'r1' }) };
        },
    });
    vm.runInContext(pageFunction(functionName), context);
    await vm.runInContext(functionName + '()', context);
    return bodies;
}

test('Save and Save All of a tab that was never saved create the file as a page that deletes with POST', async () => {
    for (const functionName of ['saveCurrentFile', 'saveAllFiles']) {
        const bodies = await writeBody(functionName,
            { content: '# leaf-new.yaml\n\n', originalContent: '', revision: '', isNew: true, modified: true });
        assert.deepEqual(bodies, [{ content: '# leaf-new.yaml\n\n', create_only: true, page_api: 2 }], functionName);
    }
});

test('Save and Save All of an existing file send the revision and nothing else', async () => {
    for (const functionName of ['saveCurrentFile', 'saveAllFiles']) {
        const bodies = await writeBody(functionName,
            { content: 'a: 2\n', originalContent: 'a: 1\n', revision: 'r0', isNew: false, modified: true });
        assert.deepEqual(bodies, [{ content: 'a: 2\n', expected_revision: 'r0' }], functionName);
    }
});
