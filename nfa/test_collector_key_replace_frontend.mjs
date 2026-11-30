// Setup > SSH keys: a collector key that could not be read is not a missing
// key, and replacing a key always goes through "Confirm replace".
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = fs.readFileSync(new URL('../html/setup.html', import.meta.url), 'utf8');
const reply = data => ({ ok: true, status: 200, json: async () => data });

function harness(keyReplies) {
    const elements = new Map();
    const element = id => {
        if (!elements.has(id)) elements.set(id, { value: '', textContent: '', className: '', style: {}, focus() {} });
        return elements.get(id);
    };
    const posts = [], statuses = new Map(), replies = [];
    const context = {
        document: { getElementById: element },
        setStatus: (id, message, kind) => statuses.set(id, { message, kind }),
        setTimeout: () => 0,
        window: { confirm: () => true },
        keyExists: false,
        genArmed: false,
        fetch: async (url, options = {}) => {
            if (url.includes('get-ssh-key')) {
                const next = keyReplies.shift();
                if (next instanceof Error) throw next;
                return reply(next);
            }
            posts.push({ url, body: JSON.parse(options.body) });
            return reply(replies.length ? replies.shift() : { success: true });
        },
    };
    const start = page.indexOf('async function loadSSHKeyInfo()');
    const end = page.indexOf('function uploadKey(input)', start);
    assert.ok(start > 0 && end > start);
    vm.createContext(context);
    vm.runInContext(page.slice(start, end), context);
    return {
        context, posts, element,
        queue: data => replies.push(data),
        badge: () => element('key-state').textContent,
        button: () => element('gen-btn').textContent,
        message: () => statuses.get('key-progress')?.message,
    };
}

test('a key read that failed is shown as unknown and Generate asks before replacing', async () => {
    const h = harness([new Error('502'), { success: true, public_key: 'ssh-ed25519 AAAA new' }]);
    await h.context.loadSSHKeyInfo();
    assert.equal(h.badge(), 'unknown');
    assert.equal(h.context.keyExists, true);

    await h.context.generateKey();
    assert.deepEqual(h.posts, []);
    assert.equal(h.button(), 'Confirm replace');

    await h.context.generateKey();
    assert.deepEqual(h.posts.map(post => post.body), [{ replace: true }]);
});

test('an answer without success is unknown, not "none"', async () => {
    const h = harness([{ success: false, error_code: 'inventory_busy' }]);
    await h.context.loadSSHKeyInfo();
    assert.equal(h.badge(), 'unknown');
    assert.equal(h.context.keyExists, true);
});

test('a key the server could not read is still a key', async () => {
    const h = harness([{ success: true, public_key: '', key_state: 'present' }]);
    await h.context.loadSSHKeyInfo();
    assert.equal(h.badge(), 'unreadable');
    assert.equal(h.context.keyExists, true);
});

test('with no key at all the first Generate goes straight through, unconfirmed', async () => {
    const h = harness([{ success: true, public_key: '', key_state: 'absent' },
        { success: true, public_key: 'ssh-ed25519 AAAA new' }]);
    await h.context.loadSSHKeyInfo();
    assert.equal(h.badge(), 'none');
    await h.context.generateKey();
    assert.deepEqual(h.posts.map(post => post.body), [{ replace: false }]);
    assert.equal(h.badge(), 'present');
});

test('a key the page did not know about turns the next click into a confirmation', async () => {
    const h = harness([{ success: true, public_key: '', key_state: 'absent' }]);
    await h.context.loadSSHKeyInfo();
    h.queue({ success: false, code: 'key_exists', error: 'A collector SSH key already exists.' });
    await h.context.generateKey();
    assert.match(h.message(), /already exists/);
    assert.equal(h.context.keyExists, true);

    await h.context.generateKey();
    assert.equal(h.posts.length, 1);
    assert.equal(h.button(), 'Confirm replace');
});

test('importing over an existing key says so to the server', async () => {
    const h = harness([{ success: true, public_key: 'ssh-ed25519 AAAA old' },
        { success: true, public_key: 'ssh-ed25519 AAAA new' }]);
    await h.context.loadSSHKeyInfo();
    h.element('key-import-text').value = '-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----';
    await h.context.importKey();
    assert.equal(h.posts.length, 1);
    assert.equal(h.posts[0].body.replace, true);
});
