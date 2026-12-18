// Cable Check in the browser.
//
// The login page has a second button under Sign In. It opens a session
// without a user name (auth-api.sh, action=cable) and leads to /cable.html:
// five tabs for LLDP, Cabling Matrix, Link Flap, BER and Hardware,
// and no menu. What that session may reach is the server's business and is
// tested in test_cable_check.py; here the real page scripts run in node:vm:
// the button, the page with the tabs, and where a Cable Check session is led
// when it opens another page of NFA.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const lastScript = page => page.slice(page.lastIndexOf('<script>') + '<script>'.length, page.lastIndexOf('</script>'));
const settle = () => new Promise(resolve => setImmediate(resolve));
const storageOf = stored => {
    const values = new Map(Object.entries(stored || {}));
    return {
        values,
        getItem: key => (values.has(key) ? values.get(key) : null),
        setItem: (key, value) => { values.set(key, String(value)); },
    };
};

const VIEWS = {
    cable: '/lldp.html',
    matrix: '/matrix.html',
    flap: '/monitor-results/link-flap-analysis.html',
    ber: '/monitor-results/ber-analysis.html',
    hardware: '/monitor-results/hardware-analysis.html',
};

// ── the login page ──────────────────────────────────────────────────────────

const login = read('html/login.html');

// `check` answers the session check at page load, `cable` the request of the
// button, `after` the session check that follows an opened session.
function loginPage({ check = { authenticated: false, cable_check: true }, cable, after, protocol = 'http:', stored } = {}) {
    const elements = {};
    const element = id => elements[id] ||= {
        value: '', hidden: false, disabled: false, textContent: '', shown: false,
        classList: { add() { elements[id].shown = true; }, remove() { elements[id].shown = false; } },
    };
    element('cable-btn-text').textContent = 'Cable Check';
    const location = { protocol, href: protocol + '//nfa.test/login.html' };
    const requests = [];
    const storage = storageOf(stored);
    let checks = 0;
    const window = { location };
    window.top = window;
    const context = vm.createContext({
        window, encodeURIComponent, localStorage: storage,
        document: { getElementById: element },
        fetch: async (url, options = {}) => {
            requests.push({ url, method: options.method || 'GET', cache: options.cache });
            if (url === '/auth-api?action=cable') {
                if (cable instanceof Error) throw cable;
                return { json: async () => cable };
            }
            assert.equal(url, '/auth-api?action=check');
            if (checks++ === 0) return { json: async () => check };
            if (after instanceof Error) throw after;
            return { json: async () => after };
        },
    });
    vm.runInContext(lastScript(login), context);
    return { context, element, location, requests, storage };
}

async function clicked(options) {
    const p = loginPage(options);
    await settle();
    await p.context.openCableCheck();
    return p;
}

test('the button stands under Sign In and is no part of the form', () => {
    const form = login.indexOf('</form>');
    const button = login.indexOf('<button type="button" class="cable-btn" id="cable-btn" onclick="openCableCheck()"');
    assert.ok(form > 0 && button > form, 'the button comes after the form');
    // Enter in a field signs in: the form has one button, and it is Sign In
    const inForm = login.slice(login.indexOf('<form id="login-form"'), form);
    assert.equal(inForm.match(/<button/g).length, 1);
    assert.match(inForm, /<button type="submit" class="login-btn" id="login-btn">Sign In<\/button>/);
    assert.match(login, /<span id="cable-btn-text">Cable Check<\/span>/);
    // and the two links stay under both
    assert.ok(login.indexOf('class="footer-text"') > button);
    // Its icon is drawn in the page: nothing is fetched for it
    const block = login.slice(button, login.indexOf('</button>', button));
    assert.match(block, /<svg [^>]*aria-hidden="true">/);
    assert.doesNotMatch(block, /https?:|src=/);
});

test('the button has the shape of Sign In and a colour of its own', () => {
    const rule = name => login.split('.' + name + ' {')[1].split('}')[0];
    const [signIn, cable] = [rule('login-btn'), rule('cable-btn')];
    for (const property of ['width: 100%', 'border-radius: 8px', 'font-size: 16px', 'font-weight: 600', 'cursor: pointer']) {
        assert.ok(signIn.includes(property) && cable.includes(property), property);
    }
    assert.match(signIn, /#76b900/);
    assert.match(cable, /color: #4fc3f7;/);
    assert.doesNotMatch(cable, /#76b900/);
    // A hidden button takes no room: display:flex would show it again
    assert.match(login, /\.cable-btn\[hidden\] \{\s*display: none;\s*\}/);
});

test('the button is shown unless the server says Cable Check is switched off', async () => {
    for (const [answer, shown] of [
        [{ authenticated: false, cable_check: true }, true],
        [{ authenticated: false }, true],                       // an answer without the word
        [{ authenticated: false, cable_check: false }, false],
    ]) {
        const p = loginPage({ check: answer });
        await settle();
        assert.equal(p.element('cable-btn').hidden, !shown, JSON.stringify(answer));
        // Remembered, so that the next visit draws the page right at once
        assert.equal(p.storage.values.get('nfa.cableCheck'), shown ? 'on' : 'off');
    }
    // What is remembered is applied before the answer is there
    assert.match(login, /if \(localStorage\.getItem\('nfa\.cableCheck'\) === 'off'\) document\.getElementById\('cable-btn'\)\.hidden = true;/);
    // A browser that remembers "off" shows the button again once it is on
    const p = loginPage({ stored: { 'nfa.cableCheck': 'off' } });
    p.element('cable-btn').hidden = true;
    await settle();
    assert.equal(p.element('cable-btn').hidden, false);
});

test('a session check that fails leaves the button as it is', async () => {
    const p = loginPage({ check: null });
    await settle();
    assert.equal(p.element('cable-btn').hidden, false);
    assert.equal(p.storage.values.has('nfa.cableCheck'), false);
});

test('a Cable Check session is no login: its holder stays on the login page', async () => {
    const cable = loginPage({ check: { authenticated: true, role: 'cable', cable_check: true } });
    await settle();
    assert.equal(cable.location.href, 'http://nfa.test/login.html');
    for (const role of ['admin', 'operator']) {
        const account = loginPage({ check: { authenticated: true, role, cable_check: true } });
        await settle();
        assert.equal(account.location.href, '/');
    }
});

test('the button opens a session and leads to the page with the five views', async () => {
    const p = await clicked({ cable: { success: true, role: 'cable' }, after: { authenticated: true, role: 'cable' } });
    assert.deepEqual(p.requests.slice(1), [
        { url: '/auth-api?action=cable', method: 'POST', cache: undefined },
        // Asked past the cache: did the browser keep the cookie?
        { url: '/auth-api?action=check', method: 'GET', cache: 'no-store' },
    ]);
    assert.equal(p.location.href, '/cable.html');
    assert.equal(p.element('error-message').shown, false);
    // No user name and no password are sent with it
    assert.doesNotMatch(lastScript(login).split('async function openCableCheck()')[1].split('\n        }\n')[0], /username|password|body:/);
});

test('a refusal is said on the page and the button can be tried again', async () => {
    const off = await clicked({ cable: { success: false, error: 'Cable Check is switched off on this NFA' } });
    assert.equal(off.location.href, 'http://nfa.test/login.html');
    assert.equal(off.element('error-message').shown, true);
    assert.equal(off.element('error-message').textContent, 'Cable Check is switched off on this NFA');
    assert.equal(off.element('cable-btn').disabled, false);
    assert.equal(off.element('cable-btn-text').textContent, 'Cable Check');
    assert.equal(off.requests.length, 2);

    const down = await clicked({ cable: new Error('network') });
    assert.equal(down.element('error-message').textContent, 'Connection error. Please try again.');
    assert.equal(down.element('cable-btn').disabled, false);
    assert.equal(down.location.href, 'http://nfa.test/login.html');
});

test('a session whose cookie the browser did not keep goes nowhere and says why', async () => {
    const http = await clicked({ cable: { success: true }, after: { authenticated: false } });
    assert.equal(http.location.href, 'http://nfa.test/login.html');
    assert.match(http.element('error-message').textContent, /did not keep the session cookie\. It holds an HTTPS session for this host/);
    assert.equal(http.element('cable-btn').disabled, false);
    const https = await clicked({ cable: { success: true }, after: { authenticated: false }, protocol: 'https:' });
    assert.match(https.element('error-message').textContent, /Allow cookies for this host and try again\.$/);
    // A check that cannot be made does not hold the visitor back
    const unknown = await clicked({ cable: { success: true }, after: new Error('network') });
    assert.equal(unknown.location.href, '/cable.html');
});

// ── the page with the five tabs ─────────────────────────────────────────────

const page = read('html/cable.html');

function cablePage({ check = { authenticated: true, role: 'cable' }, hash = '', down = false, loginInFrame = false } = {}) {
    const tabs = Object.keys(VIEWS).map(view => {
        const attributes = { 'data-view': view };
        return {
            attributes,
            getAttribute: name => attributes[name] ?? null,
            setAttribute: (name, value) => { attributes[name] = value; },
            removeAttribute: name => { delete attributes[name]; },
        };
    });
    const loads = [];
    const frameEvents = {};
    const frame = {
        style: {},
        contentWindow: { location: { replace: url => loads.push(url) } },
        contentDocument: { getElementById: id => (loginInFrame && id === 'login-form' ? {} : null) },
        addEventListener: (name, listener) => { frameEvents[name] = listener; },
    };
    const message = { textContent: '', shown: false, classList: { add() { message.shown = true; } } };
    const leave = { textContent: 'Sign in', href: '/login.html', setAttribute(name, value) { leave[name] = value; } };
    const left = [];
    const events = {};
    const requests = [];
    const storage = storageOf();
    const window = {
        location: { hash, replace: url => left.push(url) },
        addEventListener: (name, listener) => { events[name] = listener; },
    };
    const context = vm.createContext({
        window, localStorage: storage,
        document: {
            getElementById: id => ({ 'cable-view': frame, 'cable-message': message, 'cable-leave': leave })[id],
            querySelectorAll: selector => { assert.equal(selector, '.cable-tab'); return tabs; },
        },
        fetch: async (url, options = {}) => {
            requests.push({ url, cache: options.cache });
            if (down) throw new Error('network');
            return { json: async () => check };
        },
    });
    vm.runInContext(lastScript(page), context);
    const current = () => tabs.filter(tab => tab.attributes['aria-current'] === 'page').map(tab => tab.attributes['data-view']);
    return { window, frame, frameEvents, events, loads, left, leave, message, requests, storage, current };
}

test('the page is five tabs, in this order, and nothing else of NFA', () => {
    const tabs = [...page.matchAll(/<a class="cable-tab" href="#([a-z]+)" data-view="([a-z]+)" title="[^"]+">([^<]+)<\/a>/g)]
        .map(match => [match[1], match[2], match[3]]);
    assert.deepEqual(tabs, [['cable', 'cable', 'Cable'], ['matrix', 'matrix', 'Matrix'], ['flap', 'flap', 'Flap'], ['ber', 'ber', 'BER'], ['hardware', 'hardware', 'Hardware']]);
    // The five views are pages of the application, shown as they are
    const views = Object.fromEntries([...lastScript(page).matchAll(/^\s+([a-z]+): '(\/[^']+)',?$/gm)].map(match => [match[1], match[2]]));
    assert.deepEqual(views, VIEWS);
    for (const address of Object.values(VIEWS)) assert.ok(fs.existsSync(new URL('../html' + address, import.meta.url)) || address.startsWith('/monitor-results/'));
    // No menu: besides the tabs the page links to the login page only
    const links = [...page.matchAll(/href="([^"]+)"/g)].map(match => match[1]);
    assert.deepEqual(links, ['/png/nfa-mark.svg', '#cable', '#matrix', '#flap', '#ber', '#hardware', '/login.html']);
    // and it loads what every page of NFA loads, from this NFA
    assert.deepEqual([...page.matchAll(/<script src="([^"]+)"/g)].map(match => match[1]), ['/css/theme.js']);
    assert.doesNotMatch(page, /https?:\/\//);
    assert.match(page, /<iframe id="cable-view" name="cable-view" title="Cable Check view"><\/iframe>/);
});

test('it opens on the Cable view, which is the LLDP page', async () => {
    const p = cablePage();
    await settle();
    assert.deepEqual(p.requests, [{ url: '/auth-api?action=check', cache: 'no-store' }]);
    assert.deepEqual(p.loads, ['/lldp.html']);
    assert.deepEqual(p.current(), ['cable']);
    assert.equal(p.leave.textContent, 'Sign in');
    assert.equal(p.leave.href, '/login.html');
    // The reports hide their admin-only button by the role they find here
    assert.equal(p.storage.values.get('nfa_role'), 'cable');
});

test('a tab shows its view and the address keeps it', async () => {
    const p = cablePage({ hash: '#ber' });
    await settle();
    assert.deepEqual(p.loads, [VIEWS.ber]);
    assert.deepEqual(p.current(), ['ber']);
    for (const view of ['hardware', 'flap', 'matrix', 'cable']) {
        p.window.location.hash = '#' + view;
        p.events.hashchange();
        assert.equal(p.loads.at(-1), VIEWS[view]);
        assert.deepEqual(p.current(), [view]);
    }
    // The view that is shown is not loaded again
    const count = p.loads.length;
    p.events.hashchange();
    assert.equal(p.loads.length, count);
});

test('a Matrix bookmark opens the dedicated page directly', async () => {
    const p = cablePage({ hash: '#matrix' });
    await settle();
    assert.deepEqual(p.loads, ['/matrix.html']);
    assert.deepEqual(p.current(), ['matrix']);
});

test('an address that names no view shows the Cable view', async () => {
    for (const hash of ['#setup', '#/setup.html', '#constructor', '#__proto__', '#toString', '#BER', '#', '#ber/../x']) {
        const p = cablePage({ hash });
        await settle();
        assert.deepEqual(p.loads, ['/lldp.html'], hash);
        assert.deepEqual(p.current(), ['cable'], hash);
    }
});

test('without a session it leads to the login page and shows nothing', async () => {
    for (const check of [{ authenticated: false, cable_check: true }, { authenticated: false, cable_check: false }, null, {}]) {
        const p = cablePage({ check });
        await settle();
        assert.deepEqual(p.left, ['/login.html']);
        assert.deepEqual(p.loads, []);
        assert.equal(p.events.hashchange, undefined);
    }
});

test('a server that does not answer is said, and nothing is shown', async () => {
    const p = cablePage({ down: true });
    await settle();
    assert.deepEqual(p.loads, []);
    assert.deepEqual(p.left, []);
    assert.equal(p.message.shown, true);
    assert.match(p.message.textContent, /^Cannot reach the NFA web server\./);
    assert.equal(p.frame.style.display, 'none');
});

test('a report that answers with the login page takes the window there', async () => {
    // A session that ended, or Cable Check switched off: nginx answers the
    // gated reports with the login page as their body
    const ended = cablePage({ loginInFrame: true });
    await settle();
    ended.frameEvents.load();
    assert.deepEqual(ended.left, ['/login.html']);
    const fine = cablePage();
    await settle();
    fine.frameEvents.load();
    assert.deepEqual(fine.left, []);
});

test('signed in with an account the page leads back to NFA', async () => {
    for (const role of ['admin', 'operator']) {
        const p = cablePage({ check: { authenticated: true, role } });
        await settle();
        assert.deepEqual(p.loads, ['/lldp.html']);
        assert.equal(p.leave.textContent, 'Back to NFA');
        assert.equal(p.leave.href, '/');
        assert.equal(p.storage.values.get('nfa_role'), role);
    }
});

// ── the other pages ─────────────────────────────────────────────────────────

// auth.js as a page loads it. `top` is the address of the window that holds
// the page: the page itself, the shell, or the Cable Check page.
function authPage({ answer, top, framed = true, path = VIEWS.cable }) {
    const topWindow = { location: { pathname: top, href: top } };
    topWindow.top = topWindow;
    const window = framed ? { top: topWindow, location: { pathname: path, href: path } } : topWindow;
    const requests = [];
    const storage = storageOf();
    const context = vm.createContext({
        window, localStorage: storage, console: { error() {} }, setTimeout,
        document: {
            currentScript: null, head: { appendChild() {} }, createElement: () => ({}),
            addEventListener() {}, getElementById: () => null,
        },
        fetch: async url => {
            requests.push(url);
            return { status: 200, text: async () => JSON.stringify(answer) };
        },
    });
    vm.runInContext(read('html/css/auth.js'), context);
    return { auth: window.NFAAuth, topWindow, requests, storage };
}

const session = role => ({ authenticated: true, username: role === 'cable' ? 'cable-check@guest' : role, role, nfa_hostname: 'lab' });

test('a Cable Check session that opens another page is led to its own page', async () => {
    for (const [top, framed] of [['/', false], ['/index.html', true], ['/lldp.html', false], ['/matrix.html', false], ['/assets.html', false], ['/cable.html.bak', false], ['/x/cable.html', true]]) {
        const p = authPage({ answer: session('cable'), top, framed });
        assert.equal(await p.auth.checkWithRetry(), false, top);
        assert.equal(p.topWindow.location.href, '/cable.html', top);
        // Said once: it is an answer, not a failure to be tried again
        assert.equal(p.requests.length, 1);
        assert.equal(p.auth.lastCheckTransient, false);
        assert.equal(p.auth.isCable(), true);
        assert.equal(p.auth.isAdmin(), false);
        assert.equal(p.auth.isOperator(), false);
    }
});

test('inside Cable Check all its pages are shown', async () => {
    for (const path of Object.values(VIEWS)) {
        const p = authPage({ answer: session('cable'), top: '/cable.html', path });
        assert.equal(await p.auth.check(), true, path);
        assert.equal(p.topWindow.location.href, '/cable.html');
        assert.equal(p.auth.isAdmin(), false);
        assert.equal(p.storage.values.get('nfa_role'), 'cable');
    }
});

test('accounts are led nowhere, and no session still leads to the login page', async () => {
    for (const role of ['admin', 'operator']) {
        for (const top of ['/', '/cable.html']) {
            const p = authPage({ answer: session(role), top });
            assert.equal(await p.auth.check(), true);
            assert.equal(p.topWindow.location.href, top);
            assert.equal(p.auth.isCable(), false);
        }
    }
    const none = authPage({ answer: { authenticated: false, cable_check: true }, top: '/' });
    assert.equal(await none.auth.check(), false);
    assert.equal(none.topWindow.location.href, '/login.html');
});

test('the reports show Run Analysis to an admin only, so not to a Cable Check session', () => {
    const guard = read('html/css/analysis-guard.js');
    assert.match(guard, /if \(cached === 'admin'\) setHidden\(false\);\s*else if \(cached\) setHidden\(true\);/);
    assert.match(guard, /setHidden\(d\.role !== 'admin'\);/);
    // and the LLDP page its two editors
    const lldp = read('html/lldp.html');
    assert.match(lldp, /id="edit-topology" onclick="openTopologyEditor\(\)" class="btn btn-gray" style="display: none;"/);
    assert.match(lldp, /id="port-alias-btn" onclick="openPortAliasModal\(\)" class="btn btn-gray" style="display: none;"/);
    assert.match(lldp, /if \(NFAAuth\.isAdmin\(\)\) \{\s*const editBtn = document\.getElementById\('edit-topology'\);/);
});
