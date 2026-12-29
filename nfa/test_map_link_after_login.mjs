// A link to a view of the map, opened without a session: the login page goes
// on to that view. The real scripts of auth.js and login.html run in node:vm
// and share the storage of one tab.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const auth = read('html/css/auth.js');
const page = read('html/login.html');
const login = page.slice(page.lastIndexOf('<script>') + '<script>'.length, page.lastIndexOf('</script>'));

const storage = (kept = {}) => ({ kept, getItem: key => kept[key] ?? null, setItem(key, value) { kept[key] = String(value); }, removeItem(key) { delete kept[key]; } });

// A page of NFA whose session has ended, or is one of Cable Check.
async function refused(address, tab, session = { authenticated: false }) {
    const url = new URL('http://nfa.test' + address);
    const location = { pathname: url.pathname, search: url.search, hash: url.hash, href: url.href };
    const window = { location };
    window.top = window;
    const context = vm.createContext({
        window, sessionStorage: tab, localStorage: storage(), console: { error() {} },
        document: { currentScript: null, head: { appendChild() {} }, createElement: () => ({}), addEventListener() {} },
        fetch: async () => ({ status: 200, text: async () => JSON.stringify(session) }),
    });
    await vm.runInContext(auth + ';NFAAuth.check()', context);
    return location.href;
}
async function signIn(tab, { already = false, shell = null } = {}) {
    const element = { value: 'x', checked: false, classList: { add() {}, remove() {} } };
    const location = { protocol: 'http:', href: '/login.html' };
    const window = { location };
    window.top = shell ? { location: shell } : window;
    let checks = 0;
    const context = vm.createContext({
        window, sessionStorage: tab, encodeURIComponent,
        document: { getElementById: () => element },
        fetch: async url => ({ json: async () => (url.endsWith('login') ? { success: true } : { authenticated: already || checks++ > 0, role: 'operator' }) }),
    });
    vm.runInContext(login, context);
    await new Promise(resolve => setImmediate(resolve));
    if (!already) await context.handleLogin({ preventDefault() {} });
    return (shell || location).href;
}

test('a login leads on to the view a link was opened for, once', async () => {
    const tab = storage(), view = '/topology/v3.html?device=leaf-07&peer=spine-1';
    assert.equal(await refused(view, tab), '/login.html');
    assert.equal(await signIn(tab), view);
    assert.equal(await signIn(tab), '/');
    await refused(view, tab);
    assert.equal(await signIn(tab, { already: true }), view);
});

test('someone in Cable Check, which has no map, gets to it by signing in', async () => {
    const tab = storage(), view = '/topology/v3.html?device=leaf-07';
    assert.equal(await refused(view, tab, { authenticated: true, role: 'cable' }), '/cable.html');
    assert.equal(await signIn(tab), view);
});

test('every other page leads to the start page, also after a link was given up', async () => {
    const tab = storage();
    for (const address of ['/', '/index.html', '/topology/v3.html', '/device.html?device=leaf-07', '/cable.html']) {
        await refused('/topology/v2.html?device=leaf-07', tab);
        assert.equal(await refused(address, tab), '/login.html', address);
        assert.equal(await signIn(tab), '/', address);
    }
});

test('only a view of the map is gone on to', async () => {
    for (const next of ['//elsewhere.example/topology/v3.html?device=x', 'https://elsewhere.example/', '/topology/../setup.html?x', 'javascript:alert(1)', '/topology/topology.js?x']) {
        assert.equal(await signIn(storage({ 'nfa.next': next })), '/', next);
    }
});

test('a browser that keeps no storage signs in as before', async () => {
    const none = new Proxy({}, { get() { throw new Error('denied'); } });
    assert.equal(await refused('/topology/v3.html?device=leaf-07', none), '/login.html');
    assert.equal(await signIn(none), '/');
});

test('a login inside the frame opens the page again that the shell has in its address', async () => {
    const shell = hash => ({ pathname: '/', hash, href: 'still here', reload() { this.href = 'loaded again'; } });
    assert.equal(await signIn(storage(), { shell: shell('#/monitor-results/bgp-analysis.html') }), 'loaded again');
    assert.equal(await signIn(storage(), { shell: shell('') }), '/');
    // Signed in already, and the page is refused all the same: no endless reload
    assert.equal(await signIn(storage(), { shell: shell('#/setup.html'), already: true }), '/');
});

test('a page of the shell is opened again after the login, too', async () => {
    const tab = storage(), page = '/#/monitor-results/bgp-analysis.html?state=down';
    assert.equal(await refused(page, tab), '/login.html');
    assert.equal(await signIn(tab), page);
    assert.equal(await signIn(tab), '/');
    await refused('/', tab);
    assert.equal(await signIn(tab), '/');
    // What stands in the storage of the tab is not believed
    for (const next of ['/#//evil.example', '/#/\\evil.example', '//evil.example/', '/ai-api.sh']) {
        assert.equal(await signIn(storage({ 'nfa.next': next })), '/');
    }
});
