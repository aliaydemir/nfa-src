// The links of every alert led to http://100.64.1.1, the example in
// notifications.yaml: Setup showed it like a setting and saved it with the webhook.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const page = read('html/setup.html');
const start = page.indexOf('async function loadNotifications(');

async function opened(server_url, origin = 'http://nfa.example:8090', stored = {}) {
    const fields = {}, said = [];
    const context = vm.createContext({
        location: { origin }, window: {}, document: { getElementById: () => null },
        notifDirty: false, notifLoadSeq: 0, notifOpSeq: 0, notifEditVersion: 0, suppressNotifDirty: false,
        notificationsReady: false, notifRevision: null, setStatus: (id, text) => said.push(text), nfSet() {}, nfPut: (id, value) => { fields[id] = value; },
        fetch: async () => ({ json: async () => ({ success: true, revision: 'r', notifications: { server_url, ...stored } }) }),
    });
    vm.runInContext(page.slice(start, page.indexOf('\nfunction nfPayload()', start)), context);
    await vm.runInContext('loadNotifications(false)', context);
    assert.equal(context.notificationsReady, true);
    return { shown: fields['nf-server'], unsaved: context.notifDirty, said: said.at(-1) };
}
const shown = async (...with_) => (await opened(...with_)).shown;

test('the example and an empty field become the address of this page', async () => {
    const example = read('nfa/notifications.yaml').match(/^  server_url: "([^"]+)"/m)[1];
    for (const value of [example, '', undefined]) assert.equal(await shown(value), 'http://nfa.example:8090');
});

test('an address that is right on one computer only is no setting', async () => {
    // Through an SSH tunnel, as DOCKER.md advises, Setup is at localhost: every button led the reader to their own computer.
    for (const origin of ['http://localhost:8080', 'http://127.0.0.1:8080', 'http://[::1]:8080']) {
        assert.equal(await shown('', origin), '', origin);
        assert.equal(await shown('https://nfa.corp.example', origin), 'https://nfa.corp.example');
        // An earlier version saved it
        assert.equal(await shown(origin), 'http://nfa.example:8090');
    }
    assert.equal(await shown('http://localhost.corp.example'), 'http://localhost.corp.example');
});

test('an address somebody set stays', async () => {
    assert.equal(await shown('https://nfa.corp.example'), 'https://nfa.corp.example');
});

test('an address in use that the page has replaced is not in the alerts yet, and says so', async () => {
    const inUse = { enabled: true, slack_enabled: true };
    for (const stored of ['http://localhost:8080', 'http://100.64.1.1']) {
        const page = await opened(stored, 'http://nfa.example:8090', inUse);
        assert.deepEqual([page.shown, page.unsaved], ['http://nfa.example:8090', true], stored);
        assert.match(page.said, /The alerts link to this Server URL once it is saved\.$/);
        // Nobody uses the alerts, or there is nothing better to offer: no question when the page is left
        assert.equal((await opened(stored)).unsaved, false);
        assert.equal((await opened(stored, 'http://localhost:8080', inUse)).unsaved, false);
    }
    // Left out by somebody who wants no link: every visit asked to discard a change that nobody had made
    assert.deepEqual(await opened('', 'http://nfa.example:8090', inUse), { shown: 'http://nfa.example:8090', unsaved: false, said: 'Loaded notifications.yaml' });
    assert.deepEqual(await opened('https://nfa.corp.example', 'http://nfa.example:8090', inUse), { shown: 'https://nfa.corp.example', unsaved: false, said: 'Loaded notifications.yaml' });
});
