// html/css/theme.js: Dark / Light / Auto, kept in the browser. The top
// document turns the page over; a page inside the NFA shell leaves that to
// the shell and only marks itself.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/css/theme.js', import.meta.url), 'utf8');

function load({ stored, systemLight = false, top, storageFails = false, cards = [] } = {}) {
    const attributes = new Map(), listeners = {}, store = new Map(), observed = [];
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
            addEventListener: (name, listener) => { listeners[name] = listener; },
            querySelectorAll: selector => { assert.equal(selector, '.summary-card, .stat-card'); return cards; },
        },
        MutationObserver: class { constructor(changed) { this.observe = target => observed.push([target, changed]); } },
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
        ready: () => listeners.DOMContentLoaded(),
        write: (target, text) => { target.textContent = text; observed.filter(([at]) => at === target).forEach(([, changed]) => changed()); },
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
    // The browser draws an empty box white, and the filter made it black: every "off" looked on.
    assert.match(rules, /html\[data-theme="light"\]:not\(\[data-theme-own\]\) input:is\(\[type="checkbox"\], \[type="radio"\], \[type="file"\]\) \{ color-scheme: dark; \}/);
});

test('none of a problem is drawn like an excellent number, on every page and while it is open', () => {
    const card = text => {
        const names = new Set(), number = text === null ? null : { textContent: text };
        return { names, number, querySelector: () => number, classList: { toggle: (name, on) => on ? names.add(name) : names.delete(name) } };
    };
    const cards = ['0', ' 0\n', '7', '0/55', '10', '0.4%', '0/0 ports', 'N/A', '--', '\u2014', '', null].map(card);
    const page = load({ cards });
    page.ready();
    const none = () => cards.map(one => one.names.has('nfa-none'));
    // "0/55 devices reporting" is as bad as it gets
    assert.deepEqual(none(), [true, true, ...Array(10).fill(false)]);
    page.write(cards[0].number, '3');
    page.write(cards[2].number, '0');
    assert.deepEqual(none().slice(0, 4), [false, true, true, false]);
    // Only the cards of a problem change: a zero may be bad news on the others
    const css = page.styles[0].textContent;
    for (const kind of ['.card-critical', '.card-warning', '.card-down', '[class*="sev-"]']) assert.ok(css.includes(kind), kind);
    assert.doesNotMatch(css, /card-(?:excellent|good|total|info)/);
    // The cards of Provision have their own look and the same rule.
    const provision = fs.readFileSync(new URL('../html/provision.html', import.meta.url), 'utf8');
    for (const id of ['statMismatch', 'statNotProv', 'statUnreachable']) {
        assert.match(provision, new RegExp(`<div class="stat-card card-(?:critical|warning)"[^>]*><div class="stat-value" id="${id}">`), id);
    }
});
