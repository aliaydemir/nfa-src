// html/css/theme.js: Dark / Light / Auto, kept in the browser. The top
// document turns the page over; a page inside the NFA shell leaves that to
// the shell and only marks itself.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/css/theme.js', import.meta.url), 'utf8');

function load({ stored, systemLight = false, top, storageFails = false } = {}) {
    const attributes = new Map(), listeners = {}, store = new Map();
    if (stored !== undefined) store.set('nfa.theme', stored);
    const systemListeners = [];
    const system = { matches: systemLight, addEventListener: (_name, listener) => systemListeners.push(listener) };
    const styles = [];
    const window = {
        matchMedia: () => system,
        addEventListener: (name, listener) => { listeners[name] = listener; },
    };
    window.top = top === undefined ? window : top;
    const context = {
        window,
        document: {
            documentElement: {
                setAttribute: (name, value) => attributes.set(name, value),
                removeAttribute: name => attributes.delete(name),
            },
            head: { appendChild: element => styles.push(element) },
            createElement: () => ({}),
        },
        localStorage: {
            getItem: key => { if (storageFails) throw new Error('blocked'); return store.has(key) ? store.get(key) : null; },
            setItem: (key, value) => { if (storageFails) throw new Error('blocked'); store.set(key, value); },
        },
    };
    vm.createContext(context);
    vm.runInContext(source, context);
    return {
        theme: window.NFATheme, attributes, store, styles,
        system: light => { system.matches = light; systemListeners.forEach(listener => listener()); },
        storage: event => listeners.storage(event),
    };
}

test('nothing stored, an unknown value and a storage that cannot be read are dark', () => {
    for (const options of [{}, { stored: 'blue' }, { storageFails: true }]) {
        const page = load(options);
        assert.equal(page.attributes.get('data-theme'), 'dark');
        assert.equal(page.theme.choice(), 'dark');
    }
});

test('the choice is stored and shown at once; the button goes Dark, Light, Auto, Dark', () => {
    const page = load();
    const seen = [];
    page.theme.onChange((choice, shown) => seen.push([choice, shown]));
    page.theme.next();
    assert.equal(page.store.get('nfa.theme'), 'light');
    assert.equal(page.attributes.get('data-theme'), 'light');
    page.theme.next();
    assert.equal(page.store.get('nfa.theme'), 'auto');
    assert.equal(page.attributes.get('data-theme'), 'dark');
    page.theme.next();
    assert.equal(page.store.get('nfa.theme'), 'dark');
    assert.deepEqual(seen, [['dark', 'dark'], ['light', 'light'], ['auto', 'dark'], ['dark', 'dark']]);
});

test('auto follows the system while the page is open', () => {
    const page = load({ stored: 'auto', systemLight: true });
    assert.equal(page.attributes.get('data-theme'), 'light');
    page.system(false);
    assert.equal(page.attributes.get('data-theme'), 'dark');
});

test('a choice made in another document reaches this one', () => {
    const page = load();
    page.store.set('nfa.theme', 'light');
    page.storage({ key: 'some-other-key' });
    assert.equal(page.attributes.get('data-theme'), 'dark');
    page.storage({ key: 'nfa.theme' });
    assert.equal(page.attributes.get('data-theme'), 'light');
});

test('only the top document turns the page over', () => {
    const alone = load({ stored: 'light' });
    assert.equal(alone.attributes.has('data-theme-framed'), false);

    const inShell = load({ stored: 'light', top: { NFATheme: {} } });
    assert.equal(inShell.attributes.get('data-theme'), 'light');
    assert.equal(inShell.attributes.has('data-theme-framed'), true);

    // Inside a page of another origin the parent cannot be read: the page
    // looks after itself.
    const foreign = load({ stored: 'light', top: new Proxy({}, { get() { throw new Error('cross-origin'); } }) });
    assert.equal(foreign.attributes.has('data-theme-framed'), false);

    const rules = alone.styles[0].textContent;
    assert.match(rules, /html\[data-theme="light"\]:not\(\[data-theme-framed\]\):not\(\[data-theme-own\]\) \{ filter: invert\(1\) hue-rotate\(180deg\); \}/);
    // A page with a light design of its own turns back only what the shell turned over.
    assert.match(rules, /html\[data-theme="light"\]\[data-theme-framed\]\[data-theme-own\] \{ filter: invert\(1\) hue-rotate\(180deg\); \}/);
    // Pictures are turned back, the NFA marks drawn for the dark page are not.
    assert.match(rules, /html\[data-theme="light"\]:not\(\[data-theme-own\]\) img:not\(\[src\^="\/png\/nfa-"\]\)/);
});
