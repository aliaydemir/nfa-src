// The Ansible API answers 405 to a GET for every action that changes files,
// git state or switches. Each page helper that issues such an action has to
// POST it; read-only calls stay GET.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = name => fs.readFileSync(new URL('../html/' + name, import.meta.url), 'utf8');

function pageFunction(page, name) {
    const match = page.match(new RegExp('(async )?function ' + name + '\\('));
    assert.ok(match, 'function not found: ' + name);
    let depth = 0, end = page.indexOf('{', page.indexOf(')', match.index));
    for (; end < page.length; end++) {
        if (page[end] === '{') depth++;
        else if (page[end] === '}' && --depth === 0) break;
    }
    return page.slice(match.index, end + 1);
}

// Runs one page function with a recording fetch; returns [url, method, body] per request.
function recorder(pageName, functionName, globals = {}) {
    const requests = [];
    const context = vm.createContext({
        URLSearchParams, encodeURIComponent, JSON,
        fetch: async (url, options = {}) => {
            requests.push([String(url), options.method || 'GET', options.body]);
            return { json: async () => ({ success: true }) };
        },
        ...globals,
    });
    vm.runInContext(pageFunction(read(pageName), functionName), context);
    return { context, requests };
}

test('Fabric Editor posts every state-changing action and keeps its parameters in the query string', async () => {
    const { context, requests } = recorder('fabric-editor.html', 'apiCall');
    const calls = [
        ['delete', { file: 'a.yaml', expected_revision: 'r0' }, '/ansible-api?action=delete&file=a.yaml&expected_revision=r0'],
        ['generate', { host: 'leaf1', async: '1' }, '/ansible-api?action=generate&host=leaf1&async=1'],
        ['diff', { host: 'leaf1', async: '1' }, '/ansible-api?action=diff&host=leaf1&async=1'],
        ['deploy', { host: 'leaf1' }, '/ansible-api?action=deploy&host=leaf1'],
        ['git-pull', undefined, '/ansible-api?action=git-pull'],
        ['git-reset', undefined, '/ansible-api?action=git-reset'],
        ['git-reset-file', { file: 'd/a.yaml' }, '/ansible-api?action=git-reset-file&file=d%2Fa.yaml'],
    ];
    for (const [action, data] of calls) await context.apiCall(action, data);
    assert.deepEqual(requests, calls.map(([, , url]) => [url, 'POST', undefined]));
});

test('Fabric Editor keeps read-only actions on GET', async () => {
    const { context, requests } = recorder('fabric-editor.html', 'apiCall');
    await context.apiCall('read', { file: 'a' });
    for (const action of ['list', 'get-modified-files', 'git-status', 'git-log', 'git-diff']) await context.apiCall(action);
    assert.deepEqual(requests.map(([url, method]) => [url, method]), [
        ['/ansible-api?action=read&file=a', 'GET'],
        ['/ansible-api?action=list', 'GET'],
        ['/ansible-api?action=get-modified-files', 'GET'],
        ['/ansible-api?action=git-status', 'GET'],
        ['/ansible-api?action=git-log', 'GET'],
        ['/ansible-api?action=git-diff', 'GET'],
    ]);
});

test('Fabric Config posts generate, diff and deploy with the host in the query string', async () => {
    const { context, requests } = recorder('fabric-config.html', 'ansibleApiCall');
    for (const action of ['generate', 'diff', 'deploy']) await context.ansibleApiCall(action, { host: 'leaf1' });
    assert.deepEqual(requests, ['generate', 'diff', 'deploy'].map(
        action => ['/ansible-api?action=' + action + '&host=leaf1', 'POST', undefined]));
});

test('Fabric Config posts Git Reset and names the file relative to the Ansible directory', async () => {
    let confirmed;
    const { context, requests } = recorder('fabric-config.html', 'confirmGitReset', {
        // currentHostVarsFile: the file name get-device reported; null = not known, <host>.yaml is used
        selectedDevice: 'leaf1', currentHostVarsFile: null, getTargetHost: () => 'leaf1', escapeHtml: text => text,
        showOutputModal() {}, showLoading() {}, setStatus() {}, selectDevice() {},
        showConfirm: (title, message, onConfirm) => { confirmed = onConfirm; },
    });
    await context.confirmGitReset();
    assert.deepEqual(requests, []);
    await confirmed();
    assert.deepEqual(requests, [[
        '/ansible-api.sh?action=git-reset-file&base=ansible&file=inventory%2Fhost_vars%2Fleaf1.yaml', 'POST', undefined]]);
});

test('Fabric Deploy and Migration post generate, diff and deploy', async () => {
    const deploy = recorder('fabric-deploy.html', 'ansibleApiCall');
    await deploy.context.ansibleApiCall('diff', 'leaf1', true);
    await deploy.context.ansibleApiCall('generate', 'leaf1', true);
    await deploy.context.ansibleApiCall('deploy', 'leaf1');
    assert.deepEqual(deploy.requests, [
        ['/ansible-api?action=diff&async=1&host=leaf1', 'POST', undefined],
        ['/ansible-api?action=generate&async=1&host=leaf1', 'POST', undefined],
        ['/ansible-api?action=deploy&host=leaf1', 'POST', undefined],
    ]);

    const migration = recorder('fabric-migration.html', 'ansibleApiCall');
    await migration.context.ansibleApiCall('diff', 'leaf1');
    await migration.context.ansibleApiCall('generate', 'leaf1');
    assert.deepEqual(migration.requests, [
        ['/ansible-api?action=diff&async=1&host=leaf1', 'POST', undefined],
        ['/ansible-api?action=generate&async=1&host=leaf1', 'POST', undefined],
    ]);
});

test('no page issues a state-changing Ansible API action without a method', () => {
    // A fetch whose URL names such an action and whose call ends right after the URL (no options)
    const stateChanging = /action=(write|delete|generate|diff|deploy|git-commit|git-pull|git-reset|git-reset-file)(?![\w-])[^'"`]*['"`]\s*\)/;
    for (const name of fs.readdirSync(new URL('../html/', import.meta.url)).filter(file => file.endsWith('.html'))) {
        const offenders = read(name).split('\n').filter(line => line.includes('fetch(') && stateChanging.test(line));
        assert.deepEqual(offenders, [], name);
    }
});
