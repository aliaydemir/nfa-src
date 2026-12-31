// Topology v2, the page itself: its scripts run unchanged against a small
// stand-in for the browser and the server, and the tests do what a person
// does with it.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const C = require('../html/topology/v2-scene.js');
const folder = new URL('../html/topology/', import.meta.url);
const html = readFileSync(new URL('v2.html', folder), 'utf8');
const files = [...html.matchAll(/<script src="([\w-]+\.js)"><\/script>/g)].map((m) => m[1]);
const scripts = files.map((name) => new vm.Script(readFileSync(new URL(name, folder), 'utf8'), { filename: name }));
scripts.push(new vm.Script(html.slice(html.lastIndexOf('<script>') + 8, html.lastIndexOf('</script>')), { filename: 'v2.html' }));

// ---------- a browser, as far as the page needs one ----------
const START = Date.UTC(2026, 11, 1, 12, 0, 0);
const QUIET = new Set(['focus', 'blur', 'pointerleave', 'scroll']);      // events that do not bubble
const sides = (x, y, w, h) => ({ x, y, left: x, top: y, width: w, height: h, right: x + w, bottom: y + h });

class Element {
    constructor(page, tag, text) {
        Object.assign(this, { page, tagName: tag, nodeType: tag === '#text' ? 3 : 1, data: text || '', attrs: {}, childNodes: [], parentNode: null,
            handlers: {}, box: sides(0, 0, 0, 0), value: '', checked: false, scrollTop: 0, scrollLeft: 0, dataset: {} });
        this.style = { setProperty(key, value) { this[key] = value; } };
        const names = () => (this.attrs.class || '').split(/\s+/).filter(Boolean);
        const keep = (list) => { this.attrs.class = list.join(' '); };
        this.classList = {
            contains: (name) => names().includes(name),
            add: (name) => keep([...new Set([...names(), name])]),
            remove: (name) => keep(names().filter((item) => item !== name)),
            toggle: (name, on = !names().includes(name)) => { this.classList[on ? 'add' : 'remove'](name); return on; },
        };
    }
    getAttribute(key) { return key in this.attrs ? this.attrs[key] : null; }
    setAttribute(key, value) { this.attrs[key] = String(value); }
    setAttributeNS(_ns, key, value) { this.attrs[key] = String(value); }
    hasAttribute(key) { return key in this.attrs; }
    removeAttribute(key) { delete this.attrs[key]; if (key === 'style') this.style = {}; }
    get id() { return this.attrs.id || ''; }
    get hidden() { return 'hidden' in this.attrs; }
    set hidden(on) { if (on) this.attrs.hidden = ''; else delete this.attrs.hidden; }
    get children() { return this.childNodes.filter((node) => node.nodeType === 1); }
    get firstChild() { return this.childNodes[0] || null; }
    get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
    get isConnected() { let at = this; while (at.parentNode) at = at.parentNode; return at === this.page.root; }
    insertBefore(node, before) {
        node.remove();
        node.parentNode = this;
        this.childNodes.splice(before ? this.childNodes.indexOf(before) : this.childNodes.length, 0, node);
        return node;
    }
    appendChild(node) { return this.insertBefore(node, null); }
    append(...nodes) { nodes.forEach((node) => this.appendChild(typeof node === 'string' ? new Element(this.page, '#text', node) : node)); }
    remove() {
        if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter((node) => node !== this);
        this.parentNode = null;
    }
    get textContent() { return this.nodeType === 3 ? this.data : this.childNodes.map((node) => node.textContent).join(''); }
    set textContent(value) {
        this.childNodes.forEach((node) => { node.parentNode = null; });
        this.childNodes = [];
        if (value !== '') this.append(String(value));
    }
    cloneNode(deep) {
        const copy = new Element(this.page, this.tagName, this.data);
        copy.attrs = { ...this.attrs };
        Object.assign(copy.style, this.style);
        if (deep) this.childNodes.forEach((node) => copy.appendChild(node.cloneNode(true)));
        return copy;
    }
    isEqualNode(other) { return written(this) === written(other); }
    contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
    matches(selector) {
        return selector.split(',').some((part) => {
            const steps = part.trim().split(/\s+/);
            let at = this;
            if (!at.fits(steps.pop())) return false;
            while (steps.length) {
                const wanted = steps.pop();
                do { at = at.parentNode; } while (at && !at.fits(wanted));
                if (!at) return false;
            }
            return true;
        });
    }
    fits(simple) {
        const [, tag, rest] = /^([a-z]*)(.*)$/i.exec(simple);
        return (!tag || tag === this.tagName) && [...rest.matchAll(/([.#])([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]|:([\w-]+)/g)]
            .every(([, kind, name, key, value, state]) => (kind === '.' ? this.classList.contains(name) : kind === '#' ? this.id === name
                : key ? key in this.attrs && (value === undefined || this.attrs[key] === value)
                : state === 'focus-visible' && this.page.document.activeElement === this));
    }
    closest(selector) { for (let at = this; at; at = at.parentNode) if (at.nodeType === 1 && at.matches(selector)) return at; return null; }
    querySelectorAll(selector) {
        const out = [], walk = (node) => node.children.forEach((child) => { if (child.matches(selector)) out.push(child); walk(child); });
        walk(this);
        return out;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    getBoundingClientRect() { return this.box; }
    get offsetWidth() { return this.box.width; }
    get offsetHeight() { return this.box.height; }
    addEventListener(type, call) { (this.handlers[type] = this.handlers[type] || []).push(call); }
    fire(type, more) {
        const event = { type, target: this, defaultPrevented: false, ...more, preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; } };
        const way = [this];
        if (!QUIET.has(type)) { while (way[0].parentNode) way.unshift(way[0].parentNode); way.unshift(this.page.document); }
        for (const at of way.reverse()) {
            (at.handlers[type] || []).forEach((call) => call(event));
            if (event.stopped) break;
        }
        return event;
    }
    click() { return this.fire('click'); }
    focus() {
        const doc = this.page.document;
        if (doc.activeElement === this) return;
        if (doc.activeElement !== doc.body) doc.activeElement.blur();
        doc.active = this;
        this.fire('focus');
        this.fire('focusin');
    }
    blur() {
        if (this.page.document.activeElement !== this) return;
        this.page.document.active = null;
        this.fire('blur');
        this.fire('focusout');
    }
    select() {}
    setPointerCapture(id) { this.captured = id; }
    getContext() {
        const page = this.page;
        return { setTransform() {}, clearRect() { page.marks = 0; }, beginPath() {}, moveTo() { page.marks += 1; }, lineTo() {}, stroke() {} };
    }
}
const escaped = (value) => String(value).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const written = (node) => (node.nodeType === 3 ? escaped(node.data) : '<' + node.tagName
    + Object.keys(node.attrs).map((key) => ' ' + key + '="' + escaped(node.attrs[key]) + '"').join('') + '>'
    + node.childNodes.map(written).join('') + '</' + node.tagName + '>');

// ---------- a small fabric ----------
// Two spines, leaf-01 to leaf-06 in pairs, and a server on each pair.
const cable = (a, aPort, b, bPort, state = 'no', more = {}) => ({ srcDevice: a, srcIfName: aPort, tgtDevice: b, tgtIfName: bPort,
    srcPortStatus: 'UP', tgtPortStatus: 'UP', srcPortSpeed: '100G', tgtPortSpeed: '100G', is_missing: state, ...more });
const leaves = ['leaf-01', 'leaf-02', 'leaf-03', 'leaf-04', 'leaf-05', 'leaf-06'];
const fabric = () => {
    const node = (name, layer, icon, i, more = {}) => ({ name, icon, layerSortPreference: layer, primaryIP: '10.0.' + layer + '.' + i,
        model: 'SN5600', version: '5.19.0', serial_number: 'MT' + layer + '000' + i, managed: icon === 'switch',
        dcimDeviceLink: '/device.html?device=' + name, ...more });
    const nodes = [node('spine-01', 1, 'switch', 1), node('spine-02', 1, 'switch', 2), ...leaves.map((name, i) => node(name, 2, 'switch', i + 1)),
        ...[1, 2, 3].map((i) => node('server-0' + i, 3, 'server', i, { managed: false }))];
    const links = [];
    leaves.forEach((leaf, i) => {
        links.push(cable('spine-01', 'swp' + (i + 1), leaf, 'swp51'), cable('spine-02', 'swp' + (i + 1), leaf, 'swp52'));
        links.push(cable(leaf, 'swp1', 'server-0' + (Math.floor(i / 2) + 1), 'eth' + (i % 2)));
    });
    return { nodes, links };
};
const linkOf = (data, a, b) => data.links.find((l) => [l.srcDevice, l.tgtDevice].sort().join() === [a, b].sort().join());

const BGP = '/monitor-results/export/bgp.json', PLACES = '/inventory-api.sh?action=device-locations';
const documents = () => ({
    [BGP]: { generated_at: START / 1000 - 300, rows: [['leaf-01', 'spine-01', 'ESTABLISHED', 'HEALTHY'], ['leaf-02', 'spine-01', 'IDLE', 'CRITICAL']]
        .map(([device, neighbor, state, health]) => ({ device, neighbor: neighbor + '(swp51) [IPv4 Unicast]', neighbor_ip: neighbor, vrf: 'default',
            address_family: 'IPv4 Unicast', state, health, asn: 65001 })) },
    [PLACES]: { success: true, locations: { 'leaf-01': { rack: 'C04', unit: '38' } } },
});

// ---------- the page, opened ----------
const TOOLBAR = 90, PANEL = 340, SHEET = 300;
async function open(options = {}) {
    const { data = fabric(), docs = documents(), address = '', admin = true, prefs = { motion: false }, window = [1400, 860], reduced = false, wraps = 0 } = options;
    const clock = { now: START, id: 0, timers: [] };
    const page = { clock, marks: 0, requests: [], addresses: [], logins: 0, copied: [], saved: [], refuseAddress: false, observers: [] };
    const server = page.server = { data, docs, signedOut: false, failing: false, made: START / 1000 - 60, hold: null };

    // The markup of the page as a tree.
    const root = page.root = new Element(page, 'html');
    let at = root;
    const markup = html.slice(html.indexOf('<body'), html.indexOf('<script', html.indexOf('<body'))).replace(/<!--.*?-->/gs, '');
    for (const [, close, tag, attrs, single, text] of markup.matchAll(/<(\/?)([a-z][\w-]*)([^>]*?)(\/?)>|([^<]+)/gi)) {
        if (text) { if (text.trim()) at.append(text.trim()); continue; }
        if (close) { at = at.parentNode; continue; }
        const node = at.appendChild(new Element(page, tag));
        [...attrs.matchAll(/([\w:-]+)(?:="([^"]*)")?/g)].forEach(([, key, value]) => { node.attrs[key] = value || ''; });
        if (!single && !/^(?:input|br|wbr)$/.test(tag)) at = node;
    }
    const body = root.querySelector('body'), $ = page.$ = (id) => root.querySelector('#' + id);
    Object.assign(body.dataset, { motion: 'on', style: 'flow', problems: 'off' });
    const head = root.appendChild(new Element(page, 'head'));

    page.size = (w, h) => {
        ['stage', 'topo'].forEach((id) => { $(id).box = sides(0, TOOLBAR, w, h); });
        $('hint').box = sides(14, TOOLBAR + h - 26, 700, 14);
        page.observers.forEach((call) => call());
    };
    page.size(...window);
    // The numbers in the legend make the toolbar a row higher: `wraps`.
    if (wraps) {
        const box = $('topo').box, less = () => ($('legend').children.length ? wraps : 0);
        $('topo').getBoundingClientRect = () => sides(0, TOOLBAR, box.width, box.height - less());
        $('hint').getBoundingClientRect = () => sides(14, TOOLBAR + box.height - less() - 26, 700, 14);
    }
    $('tip').box = sides(0, 0, 200, 80);
    Object.defineProperty($('panel'), 'offsetWidth', { get() { return this.classList.contains('open') ? PANEL : 0; } });
    $('notices').getBoundingClientRect = () => sides(12, TOOLBAR + 10, 0, 32 * $('notices').children.filter((line) => !line.hidden).length);

    const later = (call, ms, every) => { clock.timers.push({ id: ++clock.id, at: clock.now + (ms || 0), every, call }); return clock.id; };
    const never = (id) => { clock.timers = clock.timers.filter((timer) => timer.id !== id); };
    const answer = (status, text) => ({ ok: status < 400, status, text: async () => text, json: async () => JSON.parse(text),
        headers: { get: (name) => ({ Date: new Date(clock.now), 'Last-Modified': new Date(server.made * 1000) }[name]?.toUTCString() ?? null) } });
    const reply = (url) => {
        if (url.startsWith('topology.js')) return server.failing ? answer(502, '') : answer(200, 'var topologyData = ' + JSON.stringify(server.data) + ';');
        if (server.signedOut) return answer(401, '<html>');
        if (url === '/monitor-results/.nfa-current.json') return answer(200, '{"max_age_seconds": 1800}');
        const doc = server.docs[url];
        return typeof doc === 'number' ? answer(doc, '') : doc ? answer(200, JSON.stringify(doc)) : answer(404, '');
    };
    const store = page.store = new Map(prefs ? [['nfa_topology_v2', JSON.stringify(prefs)]] : []);
    const location = page.location = { pathname: '/topology/v2.html', search: address, hash: '', get href() { return 'http://nfa.example' + this.pathname + this.search; } };
    const document = page.document = {
        handlers: {}, body, head, documentElement: root, fullscreenElement: null, hidden: false, active: null,
        get activeElement() { return this.active && this.active.isConnected ? this.active : body; },
        getElementById: $, createElement: (tag) => new Element(page, tag), createElementNS: (_ns, tag) => new Element(page, tag),
        createTextNode: (text) => new Element(page, '#text', text),
        addEventListener(type, call) { (this.handlers[type] = this.handlers[type] || []).push(call); },
    };
    const context = {
        console, document, location, URLSearchParams, setInterval: (call, ms) => later(call, ms, ms), setTimeout: later, clearTimeout: never,
        requestAnimationFrame: (call) => later(() => call(clock.now), 16), cancelAnimationFrame: never, performance: { now: () => clock.now - START + 1 },
        Date: class extends Date { constructor(...given) { super(...(given.length ? given : [clock.now])); } static now() { return clock.now; } },
        fetch: (url) => { page.requests.push(url); return new Promise((done) => { if (server.hold && url.startsWith('topology.js')) server.hold.push(done); else done(reply(url)); }); },
        localStorage: { getItem: (key) => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) },
        history: { replaceState(_state, _title, url) { if (page.refuseAddress) throw new Error('SecurityError'); location.search = url.slice(location.pathname.length); page.addresses.push(url); } },
        navigator: { clipboard: { writeText: async (text) => { page.copied.push(text); } } }, matchMedia: () => ({ matches: reduced }),
        ResizeObserver: class { constructor(call) { page.observers.push(call); } observe() {} },
        URL: { createObjectURL: (blob) => { page.saved.push(blob); return 'blob:1'; }, revokeObjectURL() {} },
        Blob: class { constructor(parts) { this.text = parts.join(''); } }, XMLSerializer: class { serializeToString(node) { return written(node); } },
        getComputedStyle: (node) => page.styleOf(node),
        NFAAuth: { check: async () => true, isAdmin: () => admin, redirectToLogin: () => { page.logins += 1; } },
    };
    context.window = context.self = context;
    vm.createContext(context);
    page.reply = reply;
    page.styleOf = () => ({ getPropertyValue: () => '', display: 'inline', opacity: '1', textTransform: 'none' });

    // Time passes: what was set to happen happens, in its order.
    page.pass = async (ms) => {
        const end = clock.now + ms, idle = () => new Promise((done) => { setImmediate(done); });
        for (;;) {
            await idle();
            const next = clock.timers.filter((timer) => timer.at <= end).sort((x, y) => x.at - y.at || x.id - y.id)[0];
            if (!next) break;
            clock.now = Math.max(clock.now, next.at);
            if (next.every) next.at += next.every; else never(next.id);
            next.call();
        }
        clock.now = end;
    };
    scripts.forEach((script) => script.runInContext(context));
    $('stage').querySelector('.nfa-lists').box = sides(0, 0, 900, SHEET);
    await page.pass(400);

    // ---------- where things are, and what a person does ----------
    // Places in the window: the layers are moved by a transform and drawn
    // `width / viewBox` times their size.
    page.view = () => {
        const sheet = $('nodes'), [, x, y, k] = /translate\((-?[\d.]+)px,(-?[\d.]+)px\) scale\(([\d.]+)\)/.exec(sheet.style.transform).map(Number);
        return { x, y, k: k * sheet.attrs.width / sheet.attrs.viewBox.split(' ')[2] };
    };
    page.device = (name) => $('nodes').children.find((node) => node.attrs['aria-label'] === name);
    page.places = () => new Map($('nodes').children.map((node) => {
        const { x, y, width, height } = node.children[0].attrs;
        return [node.attrs['aria-label'], { x: Number(x) + width / 2, y: Number(y) + height / 2, w: Number(width), h: Number(height) }];
    }));
    const inWindow = (x, y) => { const v = page.view(); return { x: x * v.k + v.x, y: y * v.k + v.y + TOOLBAR }; };
    page.spot = (name, other) => {
        const pos = page.places();
        if (!other) return inWindow(pos.get(name).x, pos.get(name).y);
        const [a, b] = L.natural(name, other) <= 0 ? [name, other] : [other, name];
        return inWindow(...C.along(C.numbers(L.edgePath(pos, a, b).d), 0.5));
    };
    page.empty = () => ({ x: 6, y: TOOLBAR + 6 });
    page.pointer = (type, at, more) => $('topo').fire('pointer' + type, { pointerId: 1, pointerType: 'mouse', button: 0, buttons: type === 'up' ? 0 : 1, clientX: at.x, clientY: at.y, ...more });
    page.rest = async (at) => { page.pointer('move', at, { buttons: 0 }); await page.pass(200); };
    page.click = async (at, more) => { page.pointer('down', at, more); page.pointer('up', at, more); await page.pass(400); };
    page.key = async (key, target, more) => { (target || document.activeElement).fire('keydown', { key, ...more }); await page.pass(400); };
    page.check = async (id, on) => { $(id).checked = on; $(id).fire('change'); await page.pass(400); };
    page.press = async (id) => { $(id).click(); await page.pass(400); };
    page.type = async (text) => { const box = $('search'); box.focus(); box.value = text; box.fire('input'); await page.pass(100); };
    // ---------- what is to be seen ----------
    page.title = () => ($('panel').classList.contains('open') ? $('panel-title').textContent : '');
    page.panel = () => $('panel-body').textContent;
    page.pill = () => $('panel-body').querySelector('.pill');
    // What is meant is drawn once more above the rest; where that is most of
    // the devices, the others are dimmed instead.
    page.lit = () => ($('topo').classList.contains('most') ? $('nodes').children.filter((node) => !node.classList.contains('off'))
        : $('lit').children.filter((node) => node.classList.contains('node'))).map((node) => node.children[2].textContent).sort();
    page.litLinks = () => lines($('lit'));
    page.notice = () => $('notices').children.filter((line) => !line.hidden).map((line) => line.children[0].textContent);
    page.sheet = () => $('stage').querySelector('.nfa-lists');
    page.rows = () => page.sheet().querySelectorAll('tbody tr');
    page.legend = () => Object.fromEntries($('legend').children.map((button) => [button.attrs['data-state'], Number(button.children[2].textContent)]));
    return page;
}
const lines = (group) => group.querySelectorAll('path').reduce((sum, path) => sum + (path.attrs.d.match(/M/g) || []).length, 0);
const near = (a, b, far = 1.5) => Math.abs(a.x - b.x) <= far && Math.abs(a.y - b.y) <= far;

// ---------- the pointer ----------
test('a drag moves the drawing wherever it starts and never selects; a press that stays is a click', async () => {
    const page = await open();
    for (const start of [() => page.spot('leaf-03'), () => page.spot('spine-01', 'leaf-02'), page.empty]) {
        const from = start(), view = page.view();
        page.pointer('down', from);
        page.pointer('move', { x: from.x + 2, y: from.y + 1 });
        assert.deepEqual(page.view(), view, 'a hand that trembles is no drag');
        for (let i = 1; i <= 6; i++) page.pointer('move', { x: from.x + i * 10, y: from.y + i * 5 });
        page.pointer('up', { x: from.x + 60, y: from.y + 30 });
        await page.pass(400);
        assert.ok(near(page.view(), { x: view.x + 60, y: view.y + 30 }), 'moved by the length of the drag');
        assert.equal(page.title(), '');
        assert.equal(page.location.search, '');
    }
    await page.click(page.spot('leaf-03'));
    assert.equal(page.title(), 'leaf-03');
    await page.click(page.spot('spine-01', 'leaf-02'));
    assert.equal(page.title(), 'leaf-02 ↔ spine-01');
    await page.click(page.empty());
    assert.equal(page.title(), '');
});

test('a button released outside the window lets the drawing go', async () => {
    const page = await open(), from = page.spot('leaf-02');
    page.pointer('down', from);
    assert.equal($captured(page), 1, 'the drawing keeps the pointer it was pressed with');
    page.pointer('move', { x: from.x + 40, y: from.y });
    const view = page.view();
    // Back in the window without a button: nobody told the page.
    page.pointer('move', { x: from.x + 200, y: from.y }, { buttons: 0 });
    assert.deepEqual(page.view(), view);
    page.pointer('up', { x: from.x + 200, y: from.y });
    for (const gone of ['pointercancel', 'lostpointercapture']) {
        page.pointer('down', from);
        page.$('topo').fire(gone, { pointerId: 1 });
        page.pointer('up', from);
        await page.pass(300);
        assert.equal(page.title(), '', gone + ' is no click');
    }
});
const $captured = (page) => page.$('topo').captured;

test('two fingers zoom about the place between them, move it along and never jump', async () => {
    const page = await open(), finger = (id) => ({ pointerId: id, pointerType: 'touch' });
    const place = (at) => { const v = page.view(); return { x: (at.x - v.x) / v.k, y: (at.y - TOOLBAR - v.y) / v.k }; };
    page.pointer('down', { x: 500, y: 400 }, finger(1));
    page.pointer('down', { x: 600, y: 400 }, finger(2));
    const before = place({ x: 550, y: 400 }), k = page.view().k;
    // Apart to twice the distance while both travel 40 to the right.
    for (let i = 1; i <= 10; i++) {
        page.pointer('move', { x: 500 - i, y: 400 }, finger(1));
        page.pointer('move', { x: 600 + i * 9, y: 400 }, finger(2));
    }
    assert.ok(Math.abs(page.view().k / k - 2) < 0.02, 'as much larger as the fingers went apart');
    assert.ok(near(place({ x: 590, y: 400 }), before, 1), 'what was between the fingers still is');
    // One finger is lifted: the other goes on from where it is.
    const view = page.view();
    page.pointer('up', { x: 690, y: 400 }, finger(2));
    page.pointer('move', { x: 490, y: 410 }, finger(1));
    assert.ok(near(page.view(), { x: view.x, y: view.y + 10 }), 'no jump');
    page.pointer('up', { x: 490, y: 410 }, finger(1));
    await page.pass(300);
    assert.equal(page.title(), '');
    // A tap is still a click.
    await page.click(page.spot('leaf-04'), finger(1));
    assert.equal(page.title(), 'leaf-04');
});

test('the wheel zooms at the pointer, whatever unit it counts in', async () => {
    const page = await open(), at = page.spot('leaf-05');
    for (const [deltaY, deltaMode] of [[-120, 0], [-3, 1]]) {
        const k = page.view().k, event = page.$('topo').fire('wheel', { clientX: at.x, clientY: at.y, deltaY, deltaMode });
        assert.ok(event.defaultPrevented);
        await page.pass(300);
        assert.ok(page.view().k > k * 1.1);
        assert.ok(near(page.spot('leaf-05'), at, 2), 'the device under the pointer stays there');
    }
    // Drawn anew at the size it has now: no enlarged picture is left on screen.
    assert.match(page.$('links').style.transform, /scale\(1\.0+\)/);
});

// ---------- what is lit ----------
test('a device lights its links and neighbours, and the rest of the drawing is not built again', async () => {
    const page = await open(), box = page.device('leaf-01'), drawn = page.$('links').firstChild;
    await page.click(page.spot('leaf-01'));
    assert.deepEqual(page.lit(), ['leaf-01', 'server-01', 'spine-01', 'spine-02']);
    assert.equal(page.litLinks(), 3);
    assert.ok(page.$('topo').classList.contains('focus'));
    assert.equal(page.device('leaf-01'), box);
    assert.equal(page.$('links').firstChild, drawn);
});

test('resting on something shows what it is, passing over it does not dim the drawing', async () => {
    const page = await open();
    page.pointer('move', page.spot('leaf-01'), { buttons: 0 });
    page.pointer('move', page.empty(), { buttons: 0 });
    await page.pass(300);
    assert.ok(!page.$('topo').classList.contains('focus'));
    await page.rest(page.spot('leaf-01'));
    assert.ok(page.$('topo').classList.contains('focus'));
    assert.match(page.$('tip').textContent, /^leaf-01switch · 10\.0\.2\.1/);
    // A click opens the panel: the tooltip does not stay on top of it.
    await page.click(page.spot('leaf-01'));
    assert.equal(page.$('tip').style.display, 'none');
});

test('when the drawing moves under a pointer that rests, what is lit is what lies there now', async () => {
    const page = await open(), at = page.spot('leaf-05');
    await page.rest(at);
    assert.deepEqual(page.lit(), ['leaf-05', 'server-03', 'spine-01', 'spine-02']);
    for (let i = 0; i < 3; i++) await page.key('+', page.document.body);
    assert.ok(!near(page.spot('leaf-05'), at, 40));
    assert.ok(!page.lit().includes('leaf-05'));
    await page.key('f', page.document.body);
    await page.pass(400);
    assert.deepEqual(page.lit(), ['leaf-05', 'server-03', 'spine-01', 'spine-02']);
    // A drag takes the device along: it still lies under the pointer, which is somewhere else now.
    page.pointer('down', at);
    for (let i = 1; i <= 5; i++) page.pointer('move', { x: at.x - i * 40, y: at.y - i * 10 });
    await page.pass(400);
    assert.deepEqual(page.lit(), [], 'nothing is lit while the drawing is held');
    page.pointer('up', { x: at.x - 200, y: at.y - 50 });
    await page.pass(400);
    assert.ok(near(page.spot('leaf-05'), { x: at.x - 200, y: at.y - 50 }));
    assert.deepEqual(page.lit(), ['leaf-05', 'server-03', 'spine-01', 'spine-02']);
});

test('every link is drawn once, healthy or not, however many share a path', async () => {
    const data = fabric();
    linkOf(data, 'leaf-01', 'spine-01').is_missing = 'yes';
    linkOf(data, 'leaf-02', 'spine-01').is_missing = 'fail';
    linkOf(data, 'leaf-03', 'server-02').is_missing = 'no_lldp';
    const page = await open({ data });
    assert.equal(lines(page.$('links')) + lines(page.$('move')), data.links.length);
    assert.equal(lines(page.$('move')), 2, 'what is a problem lies above the rest');
});

test('Problems Only keeps a traced path in sight, and the pointer finds nothing that is hidden', async () => {
    const data = fabric();
    linkOf(data, 'leaf-06', 'spine-02').is_missing = 'yes';
    const page = await open({ data });
    await page.click(page.spot('leaf-01'));
    await page.click(page.spot('leaf-04'), { shiftKey: true });
    const path = [page.lit(), page.litLinks()];
    assert.deepEqual(path, [['leaf-01', 'leaf-04', 'spine-01', 'spine-02'], 4]);
    await page.check('opt-problems', true);
    assert.deepEqual([page.lit(), page.litLinks()], path);
    assert.equal(page.title(), 'leaf-01 → leaf-04');
    // Its links can still be pointed at; a hidden one cannot.
    await page.rest(page.spot('leaf-04', 'spine-01'));
    assert.match(page.$('tip').textContent, /leaf-04 ↔ spine-01/);
    await page.rest(page.spot('leaf-05', 'server-03'));
    assert.equal(page.$('tip').style.display, 'none');
    await page.rest(page.spot('leaf-06', 'spine-02'));
    assert.match(page.$('tip').textContent, /leaf-06 ↔ spine-02.*Missing/);
});

// ---------- what is a problem, what is known ----------
test('a server that says nothing over LLDP is no problem, a switch is', async () => {
    const data = fabric();
    linkOf(data, 'leaf-01', 'server-01').is_missing = 'no_lldp';
    let page = await open({ data });
    assert.equal(page.legend().nolldp, 1, 'the legend counts every link');
    assert.equal(page.$('btn-problems').textContent, 'Problems0');
    assert.equal(page.$('nodes').querySelectorAll('.badge').length, 0);
    assert.equal(lines(page.$('move')), 0);
    await page.rest(page.spot('leaf-01', 'server-01'));
    assert.match(page.$('tip').textContent, /1 link · No LLDP/);
    await page.click(page.spot('server-01'));
    assert.match(page.panel(), /says nothing over LLDP\. Many never do, so it is not counted as a problem/);

    linkOf(data, 'leaf-02', 'spine-01').is_missing = 'no_lldp';
    page = await open({ data });
    assert.equal(page.$('btn-problems').textContent, 'Problems1');
    assert.deepEqual(page.$('nodes').querySelectorAll('.badge').map((badge) => badge.parentNode.attrs['aria-label']).sort(), ['leaf-02', 'spine-01']);
    assert.equal(lines(page.$('move')), 1);
});

test('several cables on one line are counted by state', async () => {
    const data = fabric();
    data.links.push(cable('leaf-01', 'swp53', 'spine-01', 'swp11', 'yes'), cable('leaf-02', 'swp53', 'spine-01', 'swp12'));
    const page = await open({ data });
    await page.rest(page.spot('leaf-01', 'spine-01'));
    assert.match(page.$('tip').textContent, /2 cables: 1 missing, 1 normal/);
    await page.rest(page.spot('leaf-02', 'spine-01'));
    assert.match(page.$('tip').textContent, /2 links · Normal/);
});

test('what the analyses do not know is grey and says so', async () => {
    const page = await open();
    await page.click(page.spot('leaf-01'));
    assert.deepEqual([page.pill().textContent, page.pill().attrs.class], ['ok', 'pill ok']);
    await page.click(page.spot('leaf-03'));
    assert.deepEqual([page.pill().textContent, page.pill().attrs.class], ['no analysis data', 'pill unknown']);
    assert.match(page.panel(), /The analyses do not cover this device\./);
    await page.click(page.spot('leaf-02'));
    assert.match(page.pill().attrs.class, /crit/);
    assert.deepEqual(page.$('nodes').querySelectorAll('.health').map((dot) => dot.parentNode.attrs['aria-label']), ['leaf-02']);
});

test('two devices that back each other up are marked, however the analysis spells them', async () => {
    const docs = documents();
    docs['/monitor-results/export/evpn-mh.json'] = { generated_at: START / 1000 - 300, rows: [{ esi: '03:01', status: 'healthy', reason: '',
        device_a: 'LEAF-01', bond_a: 'bond1', device_b: 'Leaf-02', bond_b: 'bond1' }] };
    const page = await open({ docs });
    assert.deepEqual(page.$('pairs').children.map((node) => node.textContent), ['', 'EVPN-MH'], 'a bracket and its label');
    await page.click(page.spot('leaf-01'));
    const peer = page.$('panel-body').querySelectorAll('td button').find((button) => button.parentNode.textContent.startsWith('EVPN-MH with'));
    assert.equal(peer.textContent, 'leaf-02');
    peer.click();
    assert.equal(page.title(), 'leaf-02');
});

test('a long name loses its middle, not the number at its end, and is whole in the tooltip', async () => {
    const data = fabric(), long = 'frontend-storage-access-leaf-01.example.net';
    data.nodes.push({ ...data.nodes[2], name: long }, { ...data.nodes[2], name: long.replace('-01', '-02') });
    data.links.push(cable(long, 'swp51', 'spine-01', 'swp21'), cable(long.replace('-01', '-02'), 'swp51', 'spine-01', 'swp22'));
    const page = await open({ data }), text = (name) => page.device(name).children[2].textContent;
    assert.ok(text(long).includes('…') && text(long).startsWith('front'));
    assert.notEqual(text(long), text(long.replace('-01', '-02')));
    await page.rest(page.spot(long));
    assert.ok(page.$('tip').textContent.startsWith(long));
});

test('the paths between two devices: how many there are, and one of them', async () => {
    const page = await open();
    await page.click(page.spot('leaf-01'));
    await page.click(page.spot('leaf-04'), { shiftKey: true });
    assert.match(page.panel(), /Hops2Equal paths2Devices on them4One of 2 equal paths/);
    await page.click(page.spot('leaf-01'));
    await page.click(page.spot('spine-02'), { shiftKey: true });
    assert.match(page.panel(), /Hops1Equal paths1Devices on them2The path/);
    // Without a Shift key: from the panel, then the other device.
    await page.click(page.spot('server-01'));
    page.$('panel-body').querySelector('[data-trace]').click();
    assert.deepEqual(page.notice(), ['Click the device the path from server-01 ends at. Esc cancels.']);
    await page.click(page.empty());
    assert.equal(page.title(), 'server-01', 'only a device is an answer');
    await page.click(page.spot('server-03'));
    assert.equal(page.title(), 'server-01 → server-03');
    assert.match(page.panel(), /One of 8 equal paths/);
    assert.deepEqual(page.notice(), []);
});

// ---------- the window ----------
// Every device is in the window, above the line of hints at its bottom.
const assertInside = (page, w, h) => page.places().forEach((p, name) => {
    const at = page.spot(name), { k } = page.view(), [x, y] = [p.w * k / 2, p.h * k / 2];
    assert.ok(at.x - x >= -1 && at.x + x <= w + 1 && at.y - TOOLBAR - y >= -1 && at.y - TOOLBAR + y <= h - 30 + 1, name);
});
test('the first view shows all of the drawing, also when the legend wraps the toolbar', async () => {
    assertInside(await open(), 1400, 860);
    const page = await open({ window: [900, 500], wraps: 200 });
    assertInside(page, 900, 300);
    // Laid out for the room there is in the end, not only scaled into it.
    assert.equal(page.$('nodes').attrs.viewBox, (await open({ window: [900, 300] })).$('nodes').attrs.viewBox);
});

test('Fit is made for the window there is, not for the one the drawing was opened in', async () => {
    const page = await open({ window: [1400, 860] }), shape = () => page.$('nodes').attrs.viewBox;
    const inside = (w, h) => assertInside(page, w, h);
    const wide = shape();
    page.pointer('down', page.empty());
    page.pointer('move', { x: 300, y: 300 });
    page.pointer('up', { x: 300, y: 300 });
    page.size(500, 900);
    await page.pass(400);
    assert.equal(shape(), wide, 'a view someone has moved is left alone');
    await page.press('btn-fit');
    assert.notEqual(shape(), wide);
    inside(500, 900);
    // Nobody moved it since: the next change of the window fits by itself,
    // but not while the page is hidden and has no size.
    const box = page.device('leaf-01');
    page.size(0, 0);
    await page.pass(400);
    assert.equal(page.device('leaf-01'), box);
    page.size(1400, 860);
    await page.pass(400);
    assert.equal(shape(), wide);
    inside(1400, 860);
});

test('the open panel does not lie over the device it describes', async () => {
    const page = await open({ window: [760, 600] });
    const names = Array.from(page.places().keys()), covered = names.filter((name) => page.spot(name).x > 760 - PANEL - 24);
    assert.ok(covered.length > 3);
    for (const name of covered) {
        await page.press('btn-fit');
        page.device(name).focus();
        await page.key('Enter', page.device(name));
        assert.equal(page.title(), name);
        assert.ok(page.spot(name).x + 30 * page.view().k < 760 - PANEL - 12, name);
        await page.press('panel-close');
    }
    // The lists and notices end where the panel begins.
    await page.click(page.spot('leaf-01'));
    assert.equal(page.sheet().style['--lists-right'], PANEL + 24 + 'px');
    await page.press('panel-close');
    assert.equal(page.sheet().style['--lists-right'], '12px');
});

// ---------- session and age ----------
test('a session that ends is said, and what is shown is no longer given as current', async () => {
    const page = await open();
    await page.click(page.spot('leaf-01'));
    assert.equal(page.pill().textContent, 'ok');
    assert.match(page.panel(), /Rack \/ unitC04 U38/);
    page.server.signedOut = true;
    await page.pass(61000);
    assert.deepEqual(page.notice(), ['Signed out: analysis details are not being updated']);
    assert.deepEqual([page.pill().textContent, page.pill().attrs.class], ['ok · not current', 'pill unknown']);
    assert.match(page.panel(), /not updated since you were signed out/);
    // Rounds that could not read anything take nothing away.
    await page.pass(11 * 60000);
    assert.match(page.panel(), /Rack \/ unitC04 U38/);
    // Through the login and back to this view.
    const link = page.$('signed-out').querySelector('a');
    assert.equal(link.attrs.href, '/login.html');
    assert.ok(link.click().defaultPrevented);
    assert.equal(page.logins, 1);
    page.server.signedOut = false;
    page.server.docs[BGP].rows[0].health = 'CRITICAL';
    await page.pass(61000);
    assert.deepEqual(page.notice(), []);
    assert.match(page.pill().attrs.class, /crit/, 'read again at once, not at the next round');
});

test('an old analysis is no verdict on the device as it is now', async () => {
    const page = await open(), current = () => [page.pill().textContent, page.pill().attrs.class];
    await page.click(page.spot('leaf-01'));
    // The map goes on, the analyses beside it do not.
    for (let i = 0; i < 34; i++) { page.server.data = { ...fabric(), generatedEpoch: page.clock.now / 1000 }; await page.pass(60000); }
    assert.deepEqual(current(), ['ok', 'pill ok']);
    for (let i = 0; i < 3; i++) { page.server.data = { ...fabric(), generatedEpoch: page.clock.now / 1000 }; await page.pass(60000); }
    assert.ok(!page.$('fresh').classList.contains('old'));
    assert.deepEqual(current(), ['ok · not current', 'pill unknown']);
    assert.ok(page.$('topo').classList.contains('outdated'), 'the red dots are only outlines');
    await page.rest(page.spot('leaf-02'));
    assert.match(page.$('tip').textContent, /analyses: critical · 1 finding · not current/);
    // The wiring is no analysis: that finding is as new as the map.
    const map = page.server.data = { ...fabric(), generatedEpoch: page.clock.now / 1000 };
    linkOf(map, 'leaf-01', 'spine-01').is_missing = 'yes';
    await page.pass(60000);
    assert.deepEqual(current(), ['critical · 1 finding', 'pill crit']);
    assert.match(page.panel(), /Analysed \d\d:\d\d \(4\d min ago\)/);
    page.server.data = { ...fabric(), generatedEpoch: page.clock.now / 1000 };
    page.server.docs[BGP].generated_at = page.clock.now / 1000;
    await page.pass(5 * 60000);
    assert.deepEqual(current(), ['ok', 'pill ok']);
    assert.ok(!page.$('topo').classList.contains('outdated'));
});

test('an answer that says nothing about the session does not end it', async () => {
    const page = await open();
    page.server.docs['/monitor-results/.nfa-current.json'] = 502;
    page.server.failing = true;
    await page.pass(61000);
    assert.deepEqual(page.notice(), ['Refresh failed · Showing last valid topology']);
});

test('a document that cannot be read keeps its last value and is named', async () => {
    const page = await open();
    await page.click(page.spot('leaf-01'));
    page.server.docs[PLACES] = 502;
    await page.pass(5 * 60000 + 1000);
    assert.match(page.panel(), /Rack \/ unitC04 U38/);
    assert.match(page.panel(), /Could not be read since \d\d:\d\d: rack and unit\. What is shown of it is the last reading\./);
    // Not there any more is an answer: nothing is known, and nothing is wrong.
    delete page.server.docs[PLACES];
    page.server.docs[BGP] = 502;
    await page.pass(5 * 60000);
    assert.doesNotMatch(page.panel(), /Rack \/ unit|rack and unit/);
    assert.match(page.panel(), /Could not be read since \d\d:\d\d: BGP\./);
    // A server has no analyses: nothing is missed there.
    await page.click(page.spot('server-01'));
    assert.doesNotMatch(page.panel(), /Could not be read/);
});

test('a page that stays open turns old by itself, also when nothing can be read', async () => {
    const page = await open(), chip = page.$('fresh');
    assert.match(chip.textContent, /^2026-12-01 \d\d:59$/);
    assert.ok(!chip.classList.contains('old'));
    page.server.failing = true;
    await page.pass(38 * 60000);
    assert.ok(!chip.classList.contains('old'), 'a run that is due may still be collecting');
    await page.pass(3 * 60000);
    assert.ok(chip.classList.contains('old'));
    assert.match(chip.textContent, /^Old data · 42 minutes · 2026-12-01 \d\d:59$/);
    assert.match(chip.title, /No newer scan has arrived/);
    // A new scan is current again.
    page.server.failing = false;
    page.server.data = { ...fabric(), generatedEpoch: page.clock.now / 1000 };
    await page.pass(61000);
    assert.ok(!chip.classList.contains('old'));
    assert.deepEqual(page.notice(), []);
});

test('an operator is offered no page that would be refused, and nobody one that knows nothing', async () => {
    const offered = async (page, name) => { await page.click(page.spot(name)); return page.panel().includes('Open device page'); };
    const admin = await open(), operator = await open({ admin: false });
    assert.equal(await offered(admin, 'leaf-01'), true);
    assert.equal(await offered(admin, 'server-01'), false, 'NFA does not manage it');
    assert.equal(await offered(operator, 'leaf-01'), false);
    assert.match(operator.panel(), /10\.0\.2\.1.*SN5600.*Links \(3\)/);
});

// ---------- links to a view ----------
test('the address opens the device, link or path it names, in whatever case', async () => {
    let page = await open({ address: '?device=LEAF-02&demo' });
    assert.equal(page.title(), 'leaf-02');
    page = await open({ address: '?device=Leaf-02&peer=SPINE-01' });
    assert.equal(page.title(), 'leaf-02 ↔ spine-01');
    page = await open({ address: '?device=leaf-02&to=leaf-05&problems=1' });
    assert.equal(page.title(), 'leaf-02 → leaf-05');
    assert.ok(page.$('opt-problems').checked);
    assert.equal(page.document.body.dataset.problems, 'on');
});

test('the address opens a device whose cable is wrong', async () => {
    // Its finding is known from the map, before any analysis was read: "Refresh failed" for a minute, above a good map
    const data = fabric();
    linkOf(data, 'leaf-02', 'spine-01').is_missing = 'yes';
    const page = await open({ data, address: '?device=leaf-02' });
    assert.deepEqual([page.title(), page.notice()], ['leaf-02', []]);
    assert.match(page.panel(), /Findings/);
});

test('an address that names nobody says so and stays as it is', async () => {
    const page = await open({ address: '?device=leaf-99' });
    assert.deepEqual(page.notice(), ['leaf-99 is not on this map']);
    assert.equal(page.title(), '');
    assert.equal(page.location.search, '?device=leaf-99');
    await page.click(page.spot('leaf-01'));
    assert.deepEqual(page.notice(), []);
    assert.equal(page.location.search, '?device=leaf-01');
    // Two devices without a cable between them: the first one, and why.
    const apart = await open({ address: '?device=leaf-01&peer=leaf-06' });
    assert.equal(apart.title(), 'leaf-01');
    assert.deepEqual(apart.notice(), ['leaf-01 and leaf-06 have no cable between them on this map']);
});

test('what a filter hides is shown when it is asked for', async () => {
    const page = await open({ address: '?device=server-02', prefs: { motion: false, endpoints: false } });
    assert.equal(page.title(), 'server-02');
    assert.ok(page.$('opt-endpoints').checked);
    assert.ok(page.device('server-03'));
});

test('the address follows what is looked at and keeps the rest of itself', async () => {
    const page = await open({ address: '?demo' }), search = () => page.location.search;
    await page.click(page.spot('leaf-01'));
    assert.equal(search(), '?demo&device=leaf-01');
    await page.click(page.spot('leaf-04'), { shiftKey: true });
    assert.equal(search(), '?demo&device=leaf-01&to=leaf-04');
    await page.click(page.spot('leaf-04', 'spine-02'));
    assert.equal(search(), '?demo&device=leaf-04&peer=spine-02');
    await page.check('opt-problems', true);
    assert.equal(search(), '?demo&device=leaf-04&peer=spine-02&problems=1');
    const changes = page.addresses.length;
    await page.pass(5 * 60000);
    assert.equal(page.addresses.length, changes, 'written only when it changes');
    await page.press('btn-link');
    assert.deepEqual(page.copied, ['http://nfa.example/topology/v2.html?demo&device=leaf-04&peer=spine-02&problems=1']);
    assert.equal(page.$('btn-link').textContent, 'Copied');
    await page.pass(2000);
    assert.equal(page.$('btn-link').textContent, 'Copy link');
    // A browser that refuses (Safari, when it is asked too often) stops nothing.
    page.refuseAddress = true;
    await page.click(page.spot('leaf-02'));
    assert.equal(page.title(), 'leaf-02');
});

// ---------- lists ----------
test('a row of the problem list goes to the cable, beside the panel and above the sheet', async () => {
    const data = fabric();
    linkOf(data, 'leaf-06', 'server-03').is_missing = 'yes';
    data.generatedEpoch = START / 1000 - 60;
    data.changes = { since: 1, previous: START / 1000 - 1000, events: [
        { at: data.generatedEpoch, a: 'leaf-06', aPort: 'swp1', b: 'server-03', bPort: 'eth1', from: 'ok', to: 'missing' }] };
    const page = await open({ data, window: [900, 760] });
    await page.check('opt-endpoints', false);
    assert.deepEqual([page.$('btn-problems').textContent, page.$('btn-changes').textContent], ['Problems1', 'Changes1'], 'the whole map, whatever is hidden');
    for (const id of ['btn-problems', 'btn-changes']) {
        await page.press(id);
        assert.equal(page.$(id).attrs['aria-pressed'], 'true');
        assert.equal(page.rows().length, 1);
        page.rows()[0].click();
        await page.pass(400);
        assert.equal(page.title(), 'leaf-06 ↔ server-03');
        ['leaf-06', 'server-03'].forEach((name) => {
            const at = page.spot(name);
            assert.ok(at.x < 900 - PANEL - 24 && at.y - TOOLBAR < 760 - SHEET, name);
        });
        // Closes only itself, then the panel.
        await page.key('Escape', page.document.body);
        assert.equal(page.$(id).attrs['aria-pressed'], 'false');
        assert.equal(page.title(), 'leaf-06 ↔ server-03');
        await page.key('Escape', page.document.body);
        assert.equal(page.title(), '');
    }
});

test('the panel of a cable names both devices and what else is known of its ports', async () => {
    const data = fabric();
    linkOf(data, 'leaf-01', 'spine-01').is_missing = 'yes';
    data.links.push(cable('leaf-01', 'swp51', 'spine-02', 'swp9', 'fail'));
    const page = await open({ data });
    await page.click(page.spot('leaf-01', 'spine-01'));
    assert.match(page.panel(), /leaf-01 swp51 is cabled to spine-02 swp9\./);
    const heads = page.$('panel-body').querySelectorAll('th button');
    assert.deepEqual(heads.map((button) => button.textContent), ['leaf-01', 'spine-01']);
    heads[1].click();
    assert.equal(page.title(), 'spine-01');
});

// ---------- search ----------
test('a device is found by name, address and serial number', async () => {
    const page = await open(), hits = () => page.$('hits').children.map((row) => row.textContent);
    await page.type('leaf');
    assert.equal(hits().length, 6);
    assert.deepEqual(page.lit(), leaves);
    assert.equal(page.$('search').attrs['aria-expanded'], 'true');
    await page.key('ArrowDown');
    await page.key('Enter');
    assert.equal(page.title(), 'leaf-02');
    assert.equal(page.$('search').value, 'leaf', 'the text stays for the next one');
    await page.type('10.0.3.2');
    assert.deepEqual(hits(), ['server-02IP 10.0.3.2']);
    await page.type('mt20003');
    assert.deepEqual(hits(), ['leaf-03serial MT20003']);
    await page.key('Enter');
    assert.equal(page.title(), 'leaf-03');
    await page.type('nobody');
    assert.match(hits()[0], /No device/);
    assert.equal(page.title(), 'leaf-03', 'nothing found changes nothing');
});

test('more matches than the list holds are counted, and a server that is switched off is found', async () => {
    const data = fabric();
    for (let i = 10; i < 30; i++) {
        data.nodes.push({ ...data.nodes[10], name: 'server-' + i });
        data.links.push(cable('leaf-01', 'swp' + i, 'server-' + i, 'eth0'));
    }
    const page = await open({ data, prefs: { motion: false, endpoints: false } });
    await page.type('server');
    assert.equal(page.$('hits').children.length, 13);
    assert.equal(page.$('hits').lastChild.textContent, '11 more');
    page.$('hits').children[0].click();
    await page.pass(400);
    assert.equal(page.title(), 'server-01');
    assert.ok(page.$('opt-endpoints').checked);
});

test('letters typed into a field are not shortcuts, and Escape closes the topmost thing only', async () => {
    const page = await open();
    await page.click(page.spot('leaf-01'));
    page.$('topo').fire('wheel', { clientX: 400, clientY: 400, deltaY: -300, deltaMode: 0 });
    await page.pass(300);
    const k = page.view().k;
    await page.type('f');
    await page.key('f');
    await page.key('-');
    assert.equal(page.view().k, k);
    await page.type('leaf');
    await page.key('Escape');
    assert.equal(page.$('search').value, '');
    assert.ok(!page.$('hits').classList.contains('open'));
    // On the page itself they are.
    await page.key('-', page.document.body);
    assert.ok(page.view().k < k);
    await page.press('btn-wide');
    await page.key('f', page.document.body);
    assert.equal(page.$('btn-fit').attrs['aria-pressed'], 'true', 'the same as the button');
    assert.ok((await page.key('/', page.document.body), page.document.activeElement === page.$('search')));
});

// ---------- new data ----------
test('a scan that found the same map changes nothing on the drawing, in whatever order it is written', async () => {
    const page = await open({ data: { ...fabric(), generatedEpoch: START / 1000 - 60 } });
    await page.click(page.spot('leaf-01'));
    page.$('panel-body').scrollTop = 120;
    const box = page.device('leaf-01'), row = page.$('panel-body').lastChild, view = page.view();
    const again = fabric();
    again.links.reverse();
    again.nodes.reverse();
    page.server.data = { ...again, generatedEpoch: START / 1000 + 50, lldpScanId: 'next', changes: { since: 1, previous: 2, events: [] } };
    await page.pass(61000);
    assert.equal(page.device('leaf-01'), box);
    assert.equal(page.$('panel-body').lastChild, row);
    assert.equal(page.$('panel-body').scrollTop, 120);
    assert.deepEqual(page.view(), view);
    assert.equal(page.$('btn-changes').textContent, 'Changes0');
});

test('a scan that found another map keeps the selection, the place and what is being typed', async () => {
    const page = await open();
    await page.click(page.spot('leaf-05'));
    page.pointer('down', page.empty());
    page.pointer('move', { x: 90, y: 140 });
    page.pointer('up', { x: 90, y: 140 });
    page.$('panel-body').scrollTop = 90;
    page.$('search').focus();
    page.$('search').value = 'spi';
    const view = page.view();
    page.server.data = fabric();
    linkOf(page.server.data, 'leaf-05', 'spine-01').is_missing = 'yes';
    await page.pass(61000);
    assert.equal(page.legend().missing, 1);
    assert.equal(page.title(), 'leaf-05');
    assert.match(page.panel(), /Missing/);
    assert.equal(page.$('panel-body').scrollTop, 90);
    assert.deepEqual(page.view(), view);
    assert.deepEqual([page.document.activeElement, page.$('search').value], [page.$('search'), 'spi']);
    // The device is gone: so is the selection, and the address says nothing else.
    page.server.data = fabric();
    page.server.data.nodes = page.server.data.nodes.filter((node) => node.name !== 'leaf-05');
    page.server.data.links = page.server.data.links.filter((l) => l.srcDevice !== 'leaf-05' && l.tgtDevice !== 'leaf-05');
    await page.pass(61000);
    assert.equal(page.title(), '');
    assert.equal(page.location.search, '');
    assert.deepEqual(page.notice(), ['leaf-05 is no longer on this map']);
});

test('a cable that is no longer there is said, one that a filter hides is not', async () => {
    const page = await open({ address: '?device=leaf-05&peer=spine-01' });
    assert.match(page.title(), /leaf-05/);
    page.server.data = fabric();
    page.server.data.links = page.server.data.links.filter((l) => l !== linkOf(page.server.data, 'leaf-05', 'spine-01'));
    await page.pass(61000);
    assert.equal(page.title(), '');
    assert.equal(page.location.search, '');
    assert.deepEqual(page.notice(), ['leaf-05 and spine-01 have no cable between them any more']);
    const other = await open({ address: '?device=server-01' });
    assert.equal(other.title(), 'server-01');
    await other.check('opt-endpoints', false);
    assert.equal(other.title(), '');
    assert.deepEqual(other.notice(), []);
});

test('new devices move the rows, not what someone looks at', async () => {
    const more = () => {
        const data = fabric(), leaf = data.nodes[2];
        for (let i = 10; i < 26; i++) {
            data.nodes.push({ ...leaf, name: 'leaf-' + i });
            data.links.push(cable('spine-01', 'swp' + i, 'leaf-' + i, 'swp51'), cable('spine-02', 'swp' + i, 'leaf-' + i, 'swp52'));
        }
        return data;
    };
    // The device that is selected; without one, what is in the middle.
    for (const choose of [(page) => page.click(page.spot('leaf-05')), async (page) => {
        const at = page.spot('leaf-05');
        page.pointer('down', at);
        page.pointer('move', { x: 700, y: TOOLBAR + 430 });
        page.pointer('up', { x: 700, y: TOOLBAR + 430 });
    }]) {
        const page = await open();
        await choose(page);
        const at = page.spot('leaf-05'), { k } = page.view(), place = page.places().get('leaf-05');
        page.server.data = more();
        await page.pass(61000);
        assert.equal(page.$('nodes').children.length, 27);
        assert.notDeepEqual(page.places().get('leaf-05'), place, 'the drawing itself is another one');
        assert.ok(near(page.spot('leaf-05'), at), 'and yet the device is where it was');
        assert.equal(page.view().k, k);
    }
});

test('a late older answer is ignored, and a failed refresh is said until the next valid map', async () => {
    const page = await open(), warning = () => page.notice().includes('Refresh failed · Showing last valid topology');
    const map = (state) => { const data = fabric(); linkOf(data, 'leaf-01', 'spine-01').is_missing = state; return data; };
    const send = async (n, data) => { page.server.data = data; page.server.hold[n](page.reply('topology.js')); await page.pass(0); };
    page.server.hold = [];
    await page.pass(120500);
    assert.equal(page.server.hold.length, 2);
    await send(1, map('yes'));
    assert.equal(page.legend().missing, 1);
    await send(0, map('no'));
    assert.equal(page.legend().missing, 1, 'the older answer came last');
    // ... also when all it brings is an error
    page.server.hold = [];
    await page.pass(120000);
    await send(1, map('yes'));
    page.server.failing = true;
    await send(0, map('no'));
    page.server.failing = false;
    assert.ok(!warning());
    page.server.hold = null;
    for (const bad of [null, { status: 'unavailable' }, { nodes: [{}], links: [] }, { nodes: [], links: [{ srcDevice: 'a', tgtDevice: 'b' }] }]) {
        page.server.failing = !bad;
        page.server.data = bad;
        await page.pass(60000);
        assert.ok(warning());
        assert.equal(page.legend().missing, 1);
        page.server.failing = false;
        page.server.data = map('yes');
        await page.pass(60000);
        assert.ok(!warning());
    }
});

test('a map that cannot be loaded at first is tried again', async () => {
    const page = await open({ data: { nodes: [], links: [] } });
    assert.match(page.$('message').textContent, /no devices yet/);
    page.server.data = fabric();
    await page.pass(61000);
    assert.equal(page.$('message').style.display, 'none');
    assert.equal(page.$('nodes').children.length, 11);
});

// ---------- motion ----------
test('motion is a choice, starts off where the system asks for less, and stops in the background', async () => {
    const data = fabric();
    linkOf(data, 'leaf-01', 'spine-01').is_missing = 'yes';
    const beats = async (page) => {
        const group = page.$('move').querySelectorAll('.s-missing')[0].firstChild, seen = new Set();
        for (let i = 0; i < 8; i++) { await page.pass(130); seen.add(group.style.opacity); }
        return seen.size;
    };
    const page = await open({ data, prefs: null });
    assert.ok(page.$('opt-motion').checked);
    assert.equal(page.$('opt-style').value, 'flow');
    assert.ok(await beats(page) > 3);
    assert.ok(page.marks > 100, 'healthy links flow');
    await page.check('opt-style', false);       // `checked` means nothing to a list
    page.$('opt-style').value = 'quiet';
    page.$('opt-style').fire('change');
    await page.pass(200);
    assert.equal(page.marks, 0, 'only the problems move');
    assert.ok(await beats(page) > 3);
    page.$('opt-style').value = 'particles';
    page.$('opt-style').fire('change');
    await page.pass(200);
    assert.equal(page.marks, 17, 'one dot on every healthy link');
    page.document.hidden = true;
    assert.equal(await beats(page), 1);
    page.document.hidden = false;
    await page.check('opt-motion', false);
    assert.equal(await beats(page), 1);
    assert.equal(page.marks, 0);
    assert.deepEqual(JSON.parse(page.store.get('nfa_topology_v2')), { motion: false, style: 'particles', endpoints: true, wide: false });
    assert.ok(!(await open({ prefs: null, reduced: true })).$('opt-motion').checked);
});

// ---------- export ----------
test('the saved drawing is all of it, as it is shown, and needs nothing from the page', async () => {
    const data = fabric();
    linkOf(data, 'leaf-01', 'spine-01').is_missing = 'yes';
    const page = await open({ data, prefs: null }), all = data.links.length;
    // What the style sheet would say about the few things that are hidden.
    page.styleOf = (node) => {
        const off = page.document.body.dataset.problems === 'on' && ['links', 'marks'].includes(node.id);
        return { getPropertyValue: (key) => (key === 'opacity' ? (off ? '0' : '1') : key === 'stroke' ? '#123456' : ''),
            display: 'inline', opacity: off ? '0' : '1', textTransform: 'none', fontFamily: 'sans-serif', backgroundColor: '#000', color: '#fff' };
    };
    const save = async () => { page.saved.length = 0; await page.press('btn-svg'); return page.saved[0].text; };
    const links = (text) => (text.match(/<path d="M[^"]*"/g) || []).join('').match(/M/g).length;
    const boxes = (text) => (text.match(/href="#ic-/g) || []).length / 2;        // href and xlink:href
    const legend = 4 + 2;           // the four lines of the legend, two icons made of paths
    page.pointer('down', page.empty());
    page.pointer('move', { x: 900, y: 700 });
    page.pointer('up', { x: 900, y: 700 });
    const whole = await save(), extra = links(whole) - all;
    assert.ok(extra >= legend, 'the lines of the legend and the icons');
    assert.equal(boxes(whole), 11, 'also what is outside the window');
    assert.doesNotMatch(whole, / class=| style=| tabindex=| id="(?!ic-)|halo/);
    assert.match(whole, /Missing 1</);
    // A selected device is drawn once more, bright, over the dimmed rest.
    await page.click(page.spot('leaf-03'));
    const picked = await save();
    assert.equal(links(picked) - extra, all + 3);
    assert.equal(boxes(picked), 11 + 4);
    // Under Problems Only the healthy links are not in the picture.
    await page.press('panel-close');
    await page.check('opt-problems', true);
    const problems = await save();
    assert.equal(links(problems) - extra, 1);
    assert.equal(page.document.body.dataset.motion, 'on', 'the page moves again');
});
