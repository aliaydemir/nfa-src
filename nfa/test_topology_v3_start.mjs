// Exercise the real page startup and shared session check without WebGL.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const read = (file) => readFileSync(new URL('../html/' + file, import.meta.url), 'utf8');
const page = read('topology/v3.html');
const startup = page.slice(page.indexOf('// ---------- start ----------'), page.lastIndexOf('    })();'));

async function open(replies, search = '') {
    const calls = [], timers = [], messages = [];
    const location = { protocol: 'http:', pathname: '/topology/v3.html', search };
    const noop = () => {};
    const context = vm.createContext({
        location, window: { location, __nfaDialogsLoaded: true }, URLSearchParams,
        document: { addEventListener: noop }, console: { error: noop },
        S: {}, V: { example: () => calls.push('example') },
        loadPrefs: noop, resize: noop, tick: noop, requestAnimationFrame: noop, rebuild: noop,
        load: () => calls.push('topology'), loadDetails: () => calls.push('details'),
        say: (message) => messages.push(message),
        setTimeout: (callback, ms) => ms <= 2000 ? callback() : timers.push(callback),
        setInterval: (_, ms) => calls.push(ms), REFRESH_MS: 60000, DETAILS_MS: 300000,
        fetch: async (url) => {
            calls.push(url);
            const status = replies.shift();
            return { status, text: async () => status === 502 ? 'Bad Gateway' : JSON.stringify({ authenticated: status === 200, role: 'operator' }) };
        },
    });
    vm.runInContext(read('css/auth.js'), context);
    await vm.runInContext(startup, context);
    return { calls, timers, messages, location };
}

const check = '/auth-api?action=check';
const live = ['topology', 60000, 'details', 300000];

test('a single gateway error still leads to the signed-in topology', async () => {
    const { calls } = await open([502, 200]);
    assert.deepEqual(calls, [check, check, ...live]);
});

test('a busy backend leaves a visible retry and starts refresh only once after recovery', async () => {
    const { calls, timers, messages } = await open([502, 502, 502, 200]);
    assert.deepEqual(calls, [check, check, check]);
    assert.match(messages.at(-1), /retry|trying again/i);
    assert.equal(timers.length, 1);
    await timers.shift()();
    assert.deepEqual(calls, [check, check, check, check, ...live]);
    assert.equal(timers.length, 0);
});

test('a signed-out viewer goes to login, an explicit demo never requests a session', async () => {
    const { calls, timers, location } = await open([401]);
    assert.equal(location.href, '/login.html');
    assert.deepEqual(calls, [check]);
    assert.equal(timers.length, 0);
    assert.deepEqual((await open([], '?demo')).calls, ['example']);
});
