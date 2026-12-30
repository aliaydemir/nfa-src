import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

// Fabric Config, Edit EVPN Multihoming on a device whose evpn_mh stores no
// df_preference (the role then renders no df-preference): the dialog shows
// "Not set" instead of 50000, an untouched save posts no df_preference, and
// the entry is gone again for a device that stores a value and for Create.

const page = fs.readFileSync(new URL('../html/fabric-config.html', import.meta.url), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
const DF_MARKUP = page.match(/<select id="evpn-mh-df-preference"[^>]*>([\s\S]*?)<\/select>/)[1];

class Option {
    constructor(value = '', text = '') { this.value = value; this.textContent = text; this.selected = false; this.attributes = {}; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    remove() { this.select.options.splice(this.select.options.indexOf(this), 1); }
}

class Element {
    constructor(id) {
        this.id = id; this.text = ''; this.textContent = ''; this.innerHTML = ''; this.style = {}; this.dataset = {};
        this.options = null;
        const classes = new Set();
        this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), contains: c => classes.has(c) };
        if (id === 'evpn-mh-df-preference') {
            this.options = [...DF_MARKUP.matchAll(/<option value="([^"]*)"[^>]*>([^<]*)/g)]
                .map(m => Object.assign(new Option(m[1], m[2]), { select: this }));
            this.options[0].selected = true;
        }
    }
    get value() {
        if (!this.options) return this.text;
        const selected = this.options.find(o => o.selected);
        return selected ? selected.value : '';
    }
    // Like a browser, a value no option carries leaves nothing selected
    set value(value) {
        if (!this.options) { this.text = String(value); return; }
        let found = false;
        for (const option of this.options) { option.selected = !found && option.value === String(value); found = found || option.selected; }
    }
    querySelector(selector) {
        const attribute = selector.match(/^option\[([a-z-]+)\]$/)[1];
        return this.options.find(o => attribute in o.attributes) || null;
    }
    appendChild(option) { option.select = this; this.options.push(option); }
    addEventListener() {}
    reset() {}
}

function open(evpnMh) {
    const elements = new Map(), posts = [];
    const element = id => {
        if (!elements.has(id)) elements.set(id, new Element(id));
        return elements.get(id);
    };
    const context = vm.createContext({
        console: { error() {}, log() {} }, URLSearchParams,
        // init() stops at the auth check, the dialog is driven directly
        NFAAuth: { check: async () => false },
        document: { getElementById: element, createElement: () => new Option(), addEventListener() {} },
        fetch: async (url, options = {}) => {
            posts.push({ action: new URL(url, 'http://nfa.test').searchParams.get('action'), body: JSON.parse(options.body) });
            return { json: async () => ({ success: true }) };
        },
    });
    vm.runInContext(script, context);
    const run = code => vm.runInContext(code, context);
    context.seed = { evpn_mh: evpnMh };
    run('refreshDevice = () => {}; selectedDevice = "leaf-07"; currentDeviceConfig = seed; currentDeviceRevision = "";');
    return { run, element, posts, df: () => element('evpn-mh-df-preference'),
        setConfig(config) { context.seed = config; run('currentDeviceConfig = seed;'); },
        save: () => run('saveEvpnMh({ preventDefault() {} })') };
}

const SYSMAC = '44:38:39:ff:0a:00';
const LISTED = ['50000 (Primary)', '40000 (Secondary)', '10000 (odd switch of a pair)'];
const texts = p => p.df().options.map(o => o.textContent);

test('Edit shows "Not set" for an evpn_mh without df_preference and an untouched save posts none', async () => {
    const p = open({ sysmac: SYSMAC });
    p.run('openEvpnMhModal(true)');
    assert.equal(p.df().value, '');
    assert.deepEqual(texts(p), [...LISTED, 'Not set (switch default)']);
    await p.save();
    assert.deepEqual(p.posts, [{ action: 'save-evpn-mh', body: { device: 'leaf-07', evpn_mh: { sysmac: SYSMAC } } }]);
    assert.match(p.element('output-modal-content').innerHTML, /DF Preference: <strong>not set<\/strong>/);
});

test('a null df_preference is shown and posted the same way', async () => {
    const p = open({ sysmac: SYSMAC, df_preference: null });
    p.run('openEvpnMhModal(true)');
    assert.equal(p.df().value, '');
    await p.save();
    assert.deepEqual(p.posts[0].body.evpn_mh, { sysmac: SYSMAC });
});

test('a value picked for such a device is posted', async () => {
    const p = open({ sysmac: SYSMAC });
    p.run('openEvpnMhModal(true)');
    p.df().value = '40000';
    await p.save();
    assert.deepEqual(p.posts[0].body.evpn_mh, { sysmac: SYSMAC, df_preference: 40000 });
});

test('"Not set" is offered once and only while the stored evpn_mh has no df_preference', async () => {
    const p = open({ sysmac: SYSMAC });
    p.run('openEvpnMhModal(true)');
    p.run('openEvpnMhModal(true)');
    assert.deepEqual(texts(p), [...LISTED, 'Not set (switch default)']);

    // a device that stores a value: its value, no "Not set"
    p.setConfig({ evpn_mh: { sysmac: SYSMAC, df_preference: 20000 } });
    p.run('openEvpnMhModal(true)');
    assert.deepEqual(texts(p), [...LISTED, '20000 (current value)']);
    assert.equal(p.df().value, '20000');
    await p.save();
    assert.deepEqual(p.posts[0].body.evpn_mh, { sysmac: SYSMAC, df_preference: 20000 });

    // Create: the fixed list with its default
    p.setConfig({ evpn_mh: { sysmac: SYSMAC } });
    p.run('openEvpnMhModal(true)');
    p.run('openEvpnMhModal(false)');
    assert.deepEqual(texts(p), LISTED);
    assert.equal(p.df().value, '50000');
    await p.save();
    assert.deepEqual(p.posts[1].body.evpn_mh, { sysmac: '44:38:39:ff:XX:XX', df_preference: 50000 });
});

test('a device without vrr_ip is told which value gives it a side of the pair', () => {
    const p = open(undefined);
    const side = value => { p.df().value = value; p.run('showDfSide()'); return p.element('evpn-mh-df-side').textContent; };
    p.run('openEvpnMhModal(false)');
    assert.match(p.element('evpn-mh-df-side').textContent, /40000 the even one, 10000 the odd one\. With any other value Generate fails/);
    assert.match(side('40000'), /with 40000 it takes the even IP/);
    assert.match(side('10000'), /with 10000 it takes the odd IP/);
    for (const config of [{ vrr_ip: 'even' }, { mlag: { priority: 2000 } }]) {
        p.setConfig(config);
        assert.equal(side('50000'), '');
    }
    // A group file may set it for this device
    p.setConfig({});
    p.run('currentGroupVrrIp = true');
    assert.equal(side('40000'), '');
});
