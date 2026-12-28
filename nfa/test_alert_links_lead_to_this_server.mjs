// The links of every alert led to http://100.64.1.1, the example in
// notifications.yaml: Setup showed it like a setting and saved it with the webhook.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const page = read('html/setup.html');
const start = page.indexOf('async function loadNotifications(');

async function shown(server_url) {
    const fields = {};
    const context = vm.createContext({
        location: { origin: 'http://nfa.example:8090' }, window: {}, document: { getElementById: () => null },
        notifDirty: false, notifLoadSeq: 0, notifOpSeq: 0, notifEditVersion: 0, suppressNotifDirty: false,
        notificationsReady: false, notifRevision: null, setStatus() {}, nfSet() {}, nfPut: (id, value) => { fields[id] = value; },
        fetch: async () => ({ json: async () => ({ success: true, revision: 'r', notifications: { server_url } }) }),
    });
    vm.runInContext(page.slice(start, page.indexOf('\nfunction nfPayload()', start)), context);
    await vm.runInContext('loadNotifications(false)', context);
    assert.equal(context.notificationsReady, true);
    return fields['nf-server'];
}

test('the example and an empty field become the address of this page', async () => {
    const example = read('nfa/notifications.yaml').match(/^  server_url: "([^"]+)"/m)[1];
    for (const value of [example, '', undefined]) assert.equal(await shown(value), 'http://nfa.example:8090');
});

test('an address somebody set stays', async () => {
    assert.equal(await shown('https://nfa.corp.example'), 'https://nfa.corp.example');
});
