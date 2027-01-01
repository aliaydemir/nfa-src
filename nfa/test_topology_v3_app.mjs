// The application in html/topology/v3.html. Its own script runs in a stand-in
// for a browser (a small DOM, a graphics card that only counts what it draws,
// a clock and a server that the test moves) and is used the way an operator
// uses it: clicks, keys, new scans, a session that ends. What the pure modules
// do is tested beside them (test_topology_v3_layout.mjs and the others).
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';

const require = createRequire(import.meta.url);
const V = require('../html/topology/v3-layout.js');
const D = require('../html/topology/v2-details.js');
const read = (file) => readFileSync(new URL('../html/' + file, import.meta.url), 'utf8');
const html = read('topology/v3.html');
const WIDTH = 1400, HEIGHT = 800, PANEL = 376, SHEET = 260;
const EPOCH = 1800000000;                       // the server's clock when a page opens

// ---------- a small DOM ----------
// Selectors as the page writes them: tag, .class, [attribute], :not(), :is(), descendants and children.
const simple = (node, text) => text.match(/^[a-z][a-z0-9]*|\.[\w-]+|\[[^\]]+\]|:(?:not|is)\([^)]*\)/gi).every((piece) => {
    if (piece[0] === '.') return node.classList.contains(piece.slice(1));
    if (piece[0] === ':') return matches(node, piece.slice(piece.indexOf('(') + 1, -1)) === piece.startsWith(':is');
    if (piece[0] !== '[') return node.tagName === piece.toUpperCase();
    const [name, value] = piece.slice(1, -1).split('=');
    return name in node.attrs && (value === undefined || node.attrs[name] === value);
});
const matches = (node, selector) => selector.split(/,(?![^(]*\))/).some((one) => {
    const parts = one.trim().replace(/\s*>\s*/g, ' >').split(/ (?![^(]*\))/).reverse();
    let at = node, direct = false;
    return parts.every((part, k) => {
        const want = part.replace('>', '');
        if (k) do at = at.parentNode; while (at?.parentNode && !direct && !simple(at, want));
        direct = part[0] === '>';
        return !!at && at.tagName !== '#TEXT' && simple(at, want);
    });
});
class Element {
    constructor(tag, doc) {
        const names = new Set();
        Object.assign(this, { tagName: tag.toUpperCase(), doc, attrs: {}, childNodes: [], parentNode: null, listeners: [],
            hidden: false, disabled: false, checked: false, scrollTop: 0, offsetWidth: 200, offsetHeight: 40,
            style: { setProperty(key, value) { this[key] = value; } },
            classList: { names, add: (name) => names.add(name), remove: (name) => names.delete(name), contains: (name) => names.has(name),
                toggle: (name, on = !names.has(name)) => { if (on) names.add(name); else names.delete(name); return on; } } });
    }
    get className() { return [...this.classList.names].join(' '); }
    set className(value) { this.classList.names.clear(); String(value).split(/\s+/).filter(Boolean).forEach(this.classList.add); }
    getAttribute(key) { return this.attrs[key] ?? null; }
    setAttribute(key, value) {
        this.attrs[key] = String(value);
        if (key === 'class') this.className = value;
        if (key === 'hidden' || key === 'disabled') this[key] = true;
        if (key === 'value') this.typed = String(value);
    }
    removeAttribute(key) { delete this.attrs[key]; }
    get title() { return this.attrs.title || ''; }
    set title(value) { this.attrs.title = String(value); }
    get href() { return this.attrs.href || ''; }
    set href(value) { this.attrs.href = String(value); }
    get open() { return 'open' in this.attrs; }
    set open(on) { if (on === this.open) return; if (on) this.attrs.open = ''; else delete this.attrs.open; this.fire('toggle', { bubbles: false }); }
    get children() { return this.childNodes.filter((node) => node.tagName !== '#TEXT'); }
    get options() { return this.children; }
    get selectedOptions() { return this.children.filter((node) => node.value === this.value); }
    get childElementCount() { return this.children.length; }
    get firstChild() { return this.childNodes[0] || null; }
    get parentElement() { return this.parentNode; }
    get value() {
        if (this.tagName === 'OPTION') return this.attrs.value ?? this.textContent;
        return this.typed ?? (this.tagName === 'SELECT' ? this.children[0]?.value : '') ?? '';
    }
    set value(value) {
        this.typed = this.tagName !== 'SELECT' || this.children.some((node) => node.value === String(value)) ? String(value) : '';
        this.selectionStart = this.selectionEnd = this.typed.length;
    }
    setSelectionRange(from, to) { this.selectionStart = from; this.selectionEnd = to; }
    get textContent() { return this.tagName === '#TEXT' ? this.text : this.childNodes.map((node) => node.textContent).join(''); }
    set textContent(value) { this.replaceChildren(...(value === '' || value == null ? [] : [String(value)])); }
    appendChild(node) { node.remove(); node.parentNode = this; this.childNodes.push(node); return node; }
    append(...items) { items.forEach((item) => this.appendChild(typeof item === 'object' ? item : Object.assign(new Element('#text', this.doc), { text: String(item) }))); }
    replaceChildren(...items) { this.childNodes.slice().forEach((node) => node.remove()); this.scrollTop = 0; this.append(...items); }
    remove() {
        if (!this.parentNode) return;
        const active = this.doc.activeElement;
        // As in Chrome: who loses the keyboard this way still hears of it.
        if (this.contains(active)) active.blur();
        if (!this.parentNode) return;
        this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this), 1);
        this.parentNode = null;
    }
    contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
    matches(selector) { return matches(this, selector); }
    closest(selector) { let at = this; while (at?.tagName && !matches(at, selector)) at = at.parentNode; return at?.tagName ? at : null; }
    querySelectorAll(selector) { return this.children.flatMap((node) => [...(matches(node, selector) ? [node] : []), ...node.querySelectorAll(selector)]); }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    getBoundingClientRect() { return { left: 0, top: 0, width: 0, height: 0 }; }
    setPointerCapture() {}
    focus() {
        if (this.doc.activeElement === this || this.disabled) return;
        this.doc.activeElement.blur?.();
        this.doc.activeElement = this;
        this.before = this.value;
        this.fire('focus', { bubbles: false });
    }
    blur() {
        if (this.doc.activeElement !== this) return;
        this.doc.activeElement = this.doc.body;
        if (this.tagName === 'INPUT' && this.value !== this.before) this.fire('change');
        this.fire('blur', { bubbles: false });
    }
    addEventListener(type, run, capture = false) { this.listeners.push({ type, run, capture: capture === true }); }
    // Down from the window to the target, and up again.
    fire(type, init = {}) {
        const event = { type, target: this, bubbles: true, button: 0, defaultPrevented: false, stopped: false,
            preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this.stopped = true; }, ...init };
        const path = [];
        for (let at = this; at; at = at.parentNode) path.push(at);
        path.push(this.doc.window);
        const call = (at, capture) => {
            if (event.stopped || (!capture && !event.bubbles && at !== this)) return;
            at.listeners.filter((item) => item.type === type && item.capture === capture).forEach((item) => item.run.call(at, event));
        };
        path.slice().reverse().forEach((at) => call(at, true));
        path.forEach((at) => call(at, false));
        return event;
    }
}

// ---------- the page, a clock and a server ----------
async function open(data, { search = '', role = 'admin', documents = {}, webgl = true, storage = {} } = {}) {
    let clock = 0, lost = false, draws = 0, uploads = 0;
    const timers = [], frames = [], observers = [], said = [], ids = {};
    const time = () => EPOCH * 1000 + clock;
    const window = { listeners: [], devicePixelRatio: 1, addEventListener: Element.prototype.addEventListener,
        matchMedia: () => ({ matches: false, addEventListener() {} }) };
    const doc = { window, hidden: false, listeners: [], createElement: (tag) => new Element(tag, doc), createElementNS: (_, tag) => new Element(tag, doc),
        getElementById: (id) => ids[id] || null, addEventListener() {}, querySelectorAll: (selector) => doc.body.querySelectorAll(selector) };
    Object.assign(doc, { head: new Element('head', doc), body: new Element('body', doc) });
    doc.activeElement = doc.body;
    const stack = [doc.body];
    const body = html.slice(html.indexOf('<body>') + 6, html.indexOf('<script src="v2-layout.js">'));
    for (const [, close, tag, attrs, text] of body.matchAll(/<(\/?)([a-z0-9]+)([^>]*)>|([^<]+)/g)) {
        if (text) { if (text.trim()) stack.at(-1).append(text.trim()); continue; }
        if (close) { stack.pop(); continue; }
        const node = stack.at(-1).appendChild(new Element(tag, doc));
        for (const [, key, value = ''] of attrs.matchAll(/([a-z-]+)(?:="([^"]*)")?/g)) node.setAttribute(key, value);
        if (node.attrs.id) ids[node.attrs.id] = node;
        if (tag !== 'input') stack.push(node);
    }
    const canvas = ids.gl, stage = ids.stage;
    // What the stylesheet does: the panel and the open list take their part of the drawing.
    canvas.getBoundingClientRect = () => ({ left: 0, top: 0, width: WIDTH - (ids.panel.classList.contains('open') ? PANEL : 0),
        height: HEIGHT - (parseFloat(stage.style['--covered']) || 0) });

    // The card draws nothing. It says what is under a pixel: the nearest device, or else a link that passes there.
    const under = (px, py) => {
        const { S, project } = page, h = canvas.getBoundingClientRect().height, x = px + .5, y = h - 1 - py + .5;
        let best = 0, near = 11;
        S.lay.nodes.forEach((n, i) => {
            const p = project(n.x, n.y, n.z), away = p ? Math.hypot(p[0] - x, p[1] - y) : Infinity;
            if (away < near) { near = away; best = i + 1; }
        });
        for (let i = 0; !best && i < S.lay.edges.length; i++) {
            const e = S.lay.edges[i];
            for (let k = 0; k <= 200; k++) {
                const p = project(...V.bezier(e.p0, e.c, e.p1, k / 200));
                if (p && Math.hypot(p[0] - x, p[1] - y) < 4) best = S.lay.nodes.length + 1 + i;
            }
        }
        return best;
    };
    const card = {
        getShaderParameter: () => true, getProgramParameter: () => true, bufferData: () => { uploads++; },
        drawArraysInstanced: () => { draws++; }, drawArrays: () => { draws++; },
        readPixels: (x, y, w, h, format, type, out) => { const id = under(x, y); [out[0], out[1], out[2]] = [id & 255, id >> 8 & 255, id >> 16]; },
    };
    const gl = new Proxy({}, { get: (_, key) => (/^[A-Z0-9_]+$/.test(String(key)) ? key : lost ? () => null : card[key] || (() => ({}))) });
    canvas.getContext = () => (webgl ? gl : null);

    const site = { data, documents, signedOut: false, down: false };
    const reply = (status, content) => ({ ok: status < 400, status, headers: { get: (key) => (key === 'Date' ? new Date(time()).toUTCString() : null) },
        text: async () => (typeof content === 'string' ? content : JSON.stringify(content)), json: async () => JSON.parse(JSON.stringify(content)) });
    const fetch = async (url) => {
        const file = url.split('?')[0], key = Object.keys(D.SOURCES).find((name) => D.SOURCES[name] === url);
        if (site.down) return reply(502, 'Bad Gateway');
        if (file === 'topology.js') return typeof site.data === 'number' ? reply(site.data, '') : reply(200, 'var topologyData = ' + JSON.stringify(site.data) + ';');
        if (site.signedOut) return reply(401, { success: false, error: 'Not authenticated' });
        if (file.endsWith('.nfa-current.json')) return reply(200, { max_age_seconds: 1800 });
        const found = key ? site.documents[key] : file === '/fabric-api.sh' ? site.traffic : undefined;
        return typeof found === 'number' ? reply(found, {}) : found ? reply(200, found) : reply(404, {});
    };
    const location = { protocol: 'https:', pathname: '/topology/v3.html', search, hash: '', get href() { return 'https://nfa.test' + this.pathname + this.search; } };
    const store = { ...storage };
    const context = vm.createContext({ window, document: doc, location, fetch, console, URLSearchParams, AbortController,
        history: { state: null, replaceState: (_, title, url) => { location.search = url.includes('?') ? url.slice(url.indexOf('?')) : ''; } },
        navigator: { clipboard: { writeText: async (text) => { said.push('copied ' + text); } } },
        localStorage: { getItem: (key) => store[key] ?? null, setItem: (key, value) => { store[key] = String(value); } },
        performance: { now: () => clock }, requestAnimationFrame: (run) => frames.push(run),
        setTimeout: (run, ms) => timers.push({ run, at: clock + ms, id: timers.length + 1 }) && timers.at(-1),
        setInterval: (run, ms) => { timers.push({ run, at: clock + ms, every: ms }); },
        clearTimeout: (timer) => { if (timers.includes(timer)) timers.splice(timers.indexOf(timer), 1); },
        ResizeObserver: class { constructor(run) { this.run = run; } observe(node) { observers.push({ node, run: this.run, size: '' }); } },
        NFAAuth: { role, checkWithRetry: async () => true, check: async () => { said.push('checked'); return true; },
            isAdmin: () => role === 'admin', redirectToLogin: () => { said.push('to the login'); } } });
    context.self = window;
    context.serverTime = time;
    vm.runInContext('Date.now = serverTime', context);
    for (const file of ['topology/v2-layout', 'topology/v2-details', 'topology/map-tools', 'topology/map-lists', 'css/analysis-scope',
        'topology/v3-layout', 'topology/v3-tools', 'topology/v3-traffic']) vm.runInContext(read(file + '.js'), context, { filename: file });
    // A peephole for the picking above and for a few checks. No statement of the page is changed.
    const script = html.slice(html.lastIndexOf('<script>') + 8, html.lastIndexOf('</script>'))
        .replace('window.NFATopology3D = {', 'Object.assign(window, { S, project, goal, lists });\n        window.NFATopology3D = {');

    const settle = () => new Promise((resolve) => { setImmediate(resolve); });
    const sizeOf = (node) => JSON.stringify(node === canvas ? canvas.getBoundingClientRect() : node.offsetHeight);
    const frame = () => {
        frames.splice(0).forEach((run) => run(clock));
        observers.forEach((seen) => { const size = sizeOf(seen.node); if (size !== seen.size) { seen.size = size; seen.run(); } });
    };
    const page = {
        $: (id) => ids[id], window, site, said, store, location, canvas,
        get S() { return window.S; }, get project() { return window.project; }, get draws() { return draws; }, get uploads() { return uploads; },
        text: (id) => ids[id].textContent,
        // Time passes: timers, answers of the server and frames, in small steps, or in large ones for a long wait.
        wait: async (ms) => {
            for (const end = clock + ms, step = ms > 120000 ? 5000 : ms > 3000 ? 250 : 16; clock < end;) {
                clock = Math.min(end, clock + step);
                for (const timer of timers.filter((item) => item.at <= clock)) {
                    if (timer.every) timer.at += timer.every; else if (timers.includes(timer)) timers.splice(timers.indexOf(timer), 1); else continue;
                    timer.run();
                }
                await settle();
                frame();
            }
        },
        // Where a device is drawn right now.
        where: (name) => window.NFATopology3D.where(name),
        shown: (name) => { const p = page.where(name), box = canvas.getBoundingClientRect(); return !!p && p[0] > 0 && p[1] > 0 && p[0] < box.width && p[1] < box.height; },
        selected: () => {
            const { S } = page, name = (i) => S.lay.nodes[i].name;
            return !S.sel ? '' : S.sel.type === 'edge' ? [S.lay.edges[S.sel.i].a, S.lay.edges[S.sel.i].b].map(name).sort().join(' - ')
                : S.sel.type === 'path' ? name(S.sel.i) + ' > ' + name(S.sel.j) : name(S.sel.i);
        },
        point: (type, x, y, init = {}, target = canvas) => target.fire(type, { pointerId: 1, clientX: x, clientY: y, ...init }),
        // A press goes to what lies on top there: the panel, once it is open, or the drawing.
        press: (x, y, init) => {
            const target = x < canvas.getBoundingClientRect().width ? canvas : ids['panel-body'];
            for (const type of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) page.point(type, x, y, init, target);
        },
        click: (node) => {
            if (node.disabled) return;
            node.focus();
            if (node.attrs.type === 'checkbox') { node.checked = !node.checked; node.fire('change'); }
            return node.fire('click');
        },
        choose: (id, value) => { ids[id].focus(); ids[id].value = value; ids[id].fire('change'); },
        type: (field, text) => { field.focus(); field.value = text; field.fire('input'); },
        key: (key, init) => doc.activeElement.fire('keydown', { key, ...init }),
        focused: () => doc.activeElement,
        button: (label, within = 'panel-body') => ids[within].querySelectorAll('button').find((node) => node.textContent.startsWith(label)),
        rows: () => ids['panel-body'].querySelectorAll('table tr').slice(1).map((tr) => tr.children.map((cell) => cell.textContent)),
        facts: () => { const dl = ids['panel-body'].querySelector('dl').children; return Object.fromEntries(dl.filter((_, k) => k % 2 === 0).map((dt, k) => [dt.textContent, dl[2 * k + 1].textContent])); },
        lose: () => { lost = true; canvas.fire('webglcontextlost'); },
        restore: () => { lost = false; canvas.fire('webglcontextrestored'); },
        // The same map a scan later, with whatever the test changes in it.
        scan: (change = () => {}) => {
            const next = JSON.parse(JSON.stringify(site.data));
            change(next);
            site.data = Object.assign(next, { generatedEpoch: Math.floor(time() / 1000) });
        },
    };
    vm.runInContext(script, context, { filename: 'v3.html' });
    if (window.lists) Object.defineProperty(window.lists.element, 'offsetHeight', { get() { return this.classList.contains('open') ? SHEET : 0; } });
    await page.wait(1500);
    return page;
}

// ---------- an invented site ----------
// Two compute planes, each with two spines and four rail leaves, eight GPU
// servers cabled to every leaf of their half, and a frontend network.
const cable = (a, aPort, b, bPort, extra) => ({ srcDevice: a, srcIfName: aPort, tgtDevice: b, tgtIfName: bPort, srcPortStatus: 'UP',
    tgtPortStatus: 'UP', srcPortSpeed: '400Gbps', tgtPortSpeed: '400Gbps', is_missing: 'no', ...extra });
function fabric(...more) {
    const nodes = [], links = [];
    const device = (name, icon, layer, managed = icon !== 'server') => nodes.push({ name, icon, managed, layerSortPreference: layer, primaryIP: '10.0.0.' + (nodes.length + 1),
        serial_number: 'SN' + (1000 + nodes.length), model: 'MODEL-X', version: '5.19', dcimDeviceLink: managed ? '/device.html?device=' + name : '' });
    for (const p of [1, 2]) {
        for (const s of [1, 2]) device('ew-p' + p + '-spine-' + s, 'switch', 2);
        for (const r of [1, 2, 3, 4]) {
            device('ew-p' + p + '-leaf-' + r, 'switch', 4);
            for (const s of [1, 2]) for (const k of [0, 1]) links.push(cable('ew-p' + p + '-leaf-' + r, 'swp' + (s * 10 + k), 'ew-p' + p + '-spine-' + s, 'swp' + (r * 10 + k)));
        }
    }
    for (const s of [1, 2]) device('fe-spine-' + s, 'switch', 2);
    for (const r of [1, 2]) {
        device('fe-leaf-' + r, 'switch', 4);
        for (const s of [1, 2]) links.push(cable('fe-leaf-' + r, 'swp' + s, 'fe-spine-' + s, 'swp' + r));
    }
    for (let g = 1; g <= 8; g++) {
        device('gpu-0' + g, 'server', 9);
        for (const p of [1, 2]) for (const r of [1, 2, 3, 4]) links.push(cable('ew-p' + p + '-leaf-' + r, 'swp' + g, 'gpu-0' + g, 'eth' + p + r));
        links.push(cable('fe-leaf-' + (g % 2 + 1), 'swp1' + g, 'gpu-0' + g, 'bond0'));
    }
    return { nodes, links: links.concat(more), generatedEpoch: EPOCH - 300 };
}
const missing = (a, aPort, b, bPort, extra) => cable(a, aPort, b, bPort, { is_missing: 'yes', tgtPortStatus: 'DOWN', ...extra });
const unexpected = (a, aPort, b, bPort) => cable(a, aPort, b, bPort, { is_missing: 'fail' });

const STORED = 'nfa_topology_v3';
const goalOf = (page) => JSON.stringify(page.window.goal);
const REFRESH = 61000, DETAILS = 301000;

// ---------- clicks ----------
test('a double-click flies to the device under the first click, although the panel moves the drawing away from the pointer', async () => {
    const all = await open(fabric());
    // The rightmost device lies where the panel opens: there the second click lands on the panel.
    const right = all.S.lay.nodes.map((n) => n.name).sort((a, b) => all.where(b)[0] - all.where(a)[0])[0];
    assert.ok(all.where(right)[0] > WIDTH - PANEL);
    for (const [name, gap] of [['gpu-03', 90], ['ew-p2-spine-1', 350], ['fe-leaf-1', 200], [right, 90]]) {
        const page = await open(fabric());
        let through = 0;
        page.$('panel-body').addEventListener('click', () => { through++; });
        const [x, y] = page.where(name), before = goalOf(page);
        page.press(x, y);
        await page.wait(gap);
        assert.equal(page.selected(), name);
        assert.ok(Math.hypot(page.where(name)[0] - x, page.where(name)[1] - y) > 10, 'the drawing gave way to the panel');
        page.press(x, y);
        await page.wait(1000);
        assert.equal(page.selected(), name);
        assert.equal(through, 0, 'the panel that opened under the pointer was not clicked');
        const flown = goalOf(page);
        assert.notEqual(flown, before);
        page.window.NFATopology3D.select(name);
        assert.equal(goalOf(page), flown, 'the same flight as for a search');
    }
});

test('two clicks at two places, or long after each other, are two clicks', async () => {
    const page = await open(fabric());
    page.press(...page.where('gpu-03'));
    await page.wait(100);
    page.press(...page.where('gpu-06'));
    await page.wait(700);
    assert.equal(page.selected(), 'gpu-06');
    page.press(...page.where('gpu-06'));
    await page.wait(700);
    assert.equal(page.selected(), 'gpu-06');
    page.press(5, 5);
    await page.wait(100);
    assert.equal(page.selected(), '');
    assert.ok(!page.$('panel').classList.contains('open'));
});

test('nothing is drawn while nothing changes, also after a drag that ended beside the drawing', async () => {
    const page = await open(fabric());
    const idle = async () => {
        await page.wait(1500);
        const { draws } = page;
        await page.wait(1500);
        return page.draws - draws;
    };
    assert.equal(await idle(), 0);
    page.point('pointermove', 500, 400);
    page.point('pointerdown', 500, 400);
    page.point('pointermove', 600, 300);
    page.point('pointerleave', 600, -10);
    page.point('pointerup', 600, -10);
    assert.equal(await idle(), 0);
});

// ---------- the graphics card ----------
test('a lost graphics context is said, claims nothing, and everything is drawn again when it comes back', async () => {
    const page = await open(fabric());
    assert.equal(page.text('tour-text'), 'No problems');
    page.lose();
    await page.wait(500);
    assert.match(page.text('message'), /graphics context/);
    assert.equal(page.$('message').style.display, 'flex');
    assert.equal(page.text('tour-text'), 'Problems');
    const { draws, uploads } = page;
    await page.wait(2000);
    assert.equal(page.draws, draws);
    page.restore();
    await page.wait(500);
    assert.ok(page.draws > draws && page.uploads >= uploads + 6, 'shapes, devices and links are on the card again');
    await page.wait(10000);
    assert.equal(page.text('message'), '');
    assert.equal(page.$('message').style.display, 'none');
    assert.equal(page.text('tour-text'), 'No problems');
});

test('a context that stays away offers the flat drawing of the same view, and new data keeps that offer', async () => {
    const page = await open(fabric(), { search: '?device=gpu-03' });
    page.lose();
    await page.wait(9000);
    const offer = () => page.$('message').querySelector('a');
    assert.equal(offer().href, 'v2.html?device=gpu-03');
    page.scan((data) => data.links.push(missing('ew-p1-leaf-1', 'swp30', 'ew-p1-spine-1', 'swp30')));
    await page.wait(REFRESH);
    assert.equal(offer().href, 'v2.html?device=gpu-03');
    assert.equal(page.selected(), 'gpu-03');
    page.restore();
    await page.wait(500);
    assert.equal(page.text('message'), '');
    assert.equal(page.text('tour-text'), '1 problem');
});

test('a browser without WebGL2 is offered the flat drawing of the same view', async () => {
    const page = await open(fabric(), { webgl: false, search: '?device=gpu-03&to=gpu-04' });
    assert.equal(page.$('message').querySelector('a').href, 'v2.html?device=gpu-03&to=gpu-04');
    assert.ok(['search', 'btn-trace', 'scope', 'btn-next', 'btn-changes'].every((id) => page.$(id).disabled));
});

// ---------- new data ----------
test('a scan that finds the same cabling builds nothing again, only the time and the changes are new', async () => {
    const page = await open(fabric());
    const { lay, model } = page.S, { uploads } = page, time = page.text('fresh');
    assert.equal(page.text('btn-changes'), 'Changes');
    page.scan((data) => Object.assign(data, { timestamp: 'later', lldpScanId: '2', changes: { since: EPOCH, previous: EPOCH - 300, events: [] } }));
    await page.wait(REFRESH);
    assert.ok(page.S.lay === lay && page.S.model === model);
    assert.equal(page.uploads, uploads);
    assert.notEqual(page.text('fresh'), time);
    assert.equal(page.text('btn-changes'), 'Changes 0');
});

test('the tour stays at its problem when another one comes before it, and goes on from there when it was solved', async () => {
    const page = await open(fabric(...[['ew-p1-leaf-2', 'ew-p1-spine-1'], ['ew-p2-leaf-3', 'ew-p2-spine-1'], ['fe-leaf-2', 'fe-spine-1']]
        .map(([leaf, spine]) => missing(leaf, 'swp30', spine, 'swp30'))));
    const order = [];
    for (let k = 0; k < 3; k++) { page.key('n'); order.push(page.selected()); }
    assert.equal(new Set(order).size, 3);
    page.key('p');
    assert.equal(page.text('tour-text'), 'Problem 2 of 3');
    const [, second, third] = order;
    page.scan((data) => data.links.push(missing('ew-p1-leaf-1', 'swp30', 'ew-p1-spine-2', 'swp31'), missing('ew-p2-leaf-1', 'swp30', 'ew-p2-spine-2', 'swp31')));
    await page.wait(REFRESH);
    assert.equal(page.selected(), second);
    const place = page.S.stops.findIndex((stop) => stop.type === page.S.sel.type && stop.i === page.S.sel.i) + 1;
    assert.ok(place > 2, 'others come before it now');
    assert.equal(page.text('tour-text'), 'Problem ' + place + ' of 5');
    // Solved: the selection stays with the healthy link, the next problem is the one that followed.
    const leaf = second.split(' - ')[0];
    page.scan((data) => { data.links = data.links.filter((l) => !(l.is_missing === 'yes' && l.srcDevice === leaf)); });
    await page.wait(REFRESH);
    assert.equal(page.text('tour-text'), '4 problems');
    page.key('n');
    assert.equal(page.selected(), third);
});

test('what is typed, who has the keyboard and what is folded open survive a new scan', async () => {
    const page = await open(fabric(), { search: '?device=gpu-01&to=gpu-04' });
    const body = page.$('panel-body'), field = () => body.querySelector('input.field'), hop = () => body.querySelector('details');
    assert.equal(page.selected(), 'gpu-01 > gpu-04');
    hop().open = true;
    const ports = hop().textContent;
    page.type(field(), 'ew-p1');
    field().setSelectionRange(1, 3);
    body.scrollTop = 120;
    const old = field();
    page.scan((data) => data.links.push(missing('ew-p2-leaf-1', 'swp30', 'ew-p2-spine-2', 'swp31')));
    await page.wait(REFRESH);
    assert.equal(page.text('tour-text'), '1 problem');
    assert.notEqual(field(), old, 'the panel was drawn again');
    assert.equal(page.selected(), 'gpu-01 > gpu-04');
    assert.deepEqual([field().value, field().selectionStart, field().selectionEnd, page.focused() === field()], ['ew-p1', 1, 3, true]);
    assert.ok(hop().open);
    assert.equal(hop().textContent, ports);
    assert.equal(body.scrollTop, 120);
    // The devices offered for it are still offered, unless they were put away.
    const offered = () => body.querySelectorAll('.hits.open').length;
    assert.equal(offered(), 1);
    page.key('Escape');
    page.scan((data) => data.links.push(missing('ew-p2-leaf-2', 'swp30', 'ew-p2-spine-2', 'swp32')));
    await page.wait(REFRESH);
    assert.deepEqual([field().value, page.focused() === field(), offered()], ['ew-p1', true, 0]);
    // A row of the table that has the keyboard keeps it.
    page.window.NFATopology3D.select('ew-p1-leaf-2');
    const neighbour = () => page.button('ew-p1-spine-2');
    neighbour().focus();
    page.scan((data) => { data.links = data.links.filter((l) => l.is_missing !== 'yes'); });
    await page.wait(REFRESH);
    assert.equal(page.focused(), neighbour());
});

test('a view that showed everything goes on doing so, one that somebody chose stays', async () => {
    const grow = (data) => { for (let r = 5; r <= 40; r++) {
        data.nodes.push({ ...data.nodes.find((n) => n.name === 'ew-p1-leaf-1'), name: 'ew-p1-leaf-' + r });
        for (const s of [1, 2]) data.links.push(cable('ew-p1-leaf-' + r, 'swp' + s, 'ew-p1-spine-' + s, 'swp' + (100 + r)));
    } };
    for (const first of [fabric(), { nodes: [], links: [] }]) {
        const page = await open(first);
        page.site.data = fabric();
        page.scan(grow);
        await page.wait(REFRESH);
        await page.wait(2000);
        assert.equal(page.S.lay.nodes.length, 60);
        assert.ok(page.S.lay.nodes.every((n) => page.shown(n.name)));
    }
    const page = await open(fabric());
    page.canvas.fire('wheel', { clientX: 300, clientY: 300, deltaY: -240, deltaMode: 0 });
    await page.wait(1000);
    const chosen = goalOf(page);
    page.scan(grow);
    await page.wait(REFRESH);
    assert.equal(page.S.lay.nodes.length, 60);
    assert.equal(goalOf(page), chosen);
});

test('before the first scan there is no map, and no refresh that failed', async () => {
    const page = await open(404);
    assert.equal(page.text('fresh'), '');
    page.site.data = 502;
    await page.wait(REFRESH);
    assert.match(page.text('message'), /could not be loaded \(HTTP 502\)/);
    page.site.data = fabric();
    await page.wait(REFRESH);
    assert.equal(page.S.model.nodes.size, 24);
    page.site.data = 404;
    await page.wait(REFRESH);
    assert.match(page.text('fresh'), /^Refresh failed · /);
});

test('a device that is gone is said, and what cannot be drawn leaves the last map in place', async () => {
    const page = await open(fabric(), { search: '?device=gpu-08' });
    page.site.data = { nodes: 'none', links: [] };
    await page.wait(REFRESH);
    assert.equal(page.selected(), 'gpu-08');
    assert.match(page.text('fresh'), /^Refresh failed · /);
    // The same for one that turns out to be no map only while it is built.
    const { TopologyV3Layout: layouts } = page.window, { layout } = layouts;
    layouts.layout = (model, options) => { if (model.nodes.has('odd')) throw new Error('odd'); return layout(model, options); };
    page.site.data = fabric();
    page.scan((data) => data.nodes.push({ name: 'odd', icon: 'switch' }));
    await page.wait(REFRESH);
    assert.deepEqual([page.selected(), page.S.model.nodes.size], ['gpu-08', 24]);
    assert.match(page.text('fresh'), /^Refresh failed · /);
    page.scan((data) => { data.nodes = data.nodes.filter((n) => n.name !== 'gpu-08' && n.name !== 'odd'); });
    await page.wait(REFRESH);
    assert.equal(page.selected(), '');
    assert.match(page.text('notice'), /^gpu-08 is no longer on this map\./);
    assert.equal(page.location.search, '');
    assert.doesNotMatch(page.text('fresh'), /failed/);
    page.click(page.$('notice').querySelector('button'));
    assert.equal(page.text('notice'), '');
});

// ---------- age and session ----------
test('a page left open turns old by itself, also when no refresh succeeds', async () => {
    const page = await open(fabric());
    assert.doesNotMatch(page.text('fresh'), /Old|failed/);
    page.site.down = true;
    await page.wait(41 * 60000);
    assert.match(page.text('fresh'), /^Refresh failed · Old data · \d+ minutes · \d{4}-\d\d-\d\d \d\d:\d\d$/);
    assert.ok(page.$('fresh').classList.contains('old'));
    assert.match(page.$('fresh').title, /No newer scan has arrived/);
    // The same file again is no news either.
    page.site.down = false;
    await page.wait(REFRESH);
    assert.match(page.text('fresh'), /^Old data · /);
    page.scan();
    await page.wait(REFRESH);
    assert.ok(!page.$('fresh').classList.contains('old'));
});

const PLACES = { success: true, locations: { 'gpu-03': { rack: 'R12', unit: '7' } } };
test('a session that ended is said with a way back, and what was read before is kept and marked', async () => {
    const page = await open(fabric(), { search: '?device=gpu-03', documents: { locations: PLACES } });
    assert.equal(page.facts()['Rack / unit'], 'R12 U7');
    assert.equal(page.text('session'), '');
    page.site.signedOut = true;
    await page.wait(DETAILS);
    assert.match(page.text('session'), /^Signed out: analysis details are not being updated/);
    assert.doesNotMatch(page.text('fresh'), /failed/, 'the map itself needs no session');
    const link = page.$('session').querySelector('a');
    assert.deepEqual([link.textContent, link.href, link.attrs.target], ['Sign in', '/login.html', '_top']);
    assert.ok(!link.fire('click', { ctrlKey: true }).defaultPrevented);
    assert.ok(!page.said.includes('to the login'));
    assert.ok(link.fire('click').defaultPrevented);
    assert.ok(page.said.includes('to the login'));
    assert.equal(page.facts()['Rack / unit'], 'R12 U7');
    assert.match(page.text('panel-body'), /Rack and unit as read \d{4}-\d\d-\d\d \d\d:\d\d, not updated since \(signed out\)/);
    page.window.NFATopology3D.select('ew-p1-leaf-1');
    assert.match(page.text('panel-body'), /All analyses as read .*, not updated since \(signed out\)/);
    page.window.NFATopology3D.select('gpu-03');
    // A server that is busy says nothing about the session.
    page.site.down = true;
    await page.wait(REFRESH);
    assert.match(page.text('session'), /^Signed out/);
    // Signed in again, maybe as somebody else: asked once, then everything is read anew.
    Object.assign(page.site, { down: false, signedOut: false });
    await page.wait(REFRESH);
    assert.equal(page.text('session'), '');
    assert.equal(page.said.filter((text) => text === 'checked').length, 1);
    assert.doesNotMatch(page.text('panel-body'), /not updated since/);
});

test('one document that fails takes nothing away, and a busy server is no lost session', async () => {
    const page = await open(fabric(), { search: '?device=gpu-03', documents: { locations: PLACES } });
    page.site.documents.locations = 503;
    await page.wait(DETAILS);
    assert.equal(page.facts()['Rack / unit'], 'R12 U7');
    assert.match(page.text('panel-body'), /Rack and unit as read .*, not updated since \(HTTP 503\)/);
    assert.equal(page.text('session'), '');
    page.site.documents.locations = { success: true, locations: { 'gpu-03': { rack: 'R13', unit: '7' } } };
    await page.wait(DETAILS);
    assert.equal(page.facts()['Rack / unit'], 'R13 U7');
    assert.doesNotMatch(page.text('panel-body'), /not updated since/);
});

test('Traffic tells "could not ask" from "nothing measured"', async () => {
    const page = await open(fabric());
    const read = async (answer) => {
        page.site.traffic = answer;
        page.click(page.$('traffic'));
        await page.wait(100);
        const text = page.text('tint');
        page.click(page.$('traffic'));
        await page.wait(100);
        assert.equal(page.text('tint'), '');
        return text;
    };
    assert.match(await read({ success: true, data: { result: [] } }), /^No traffic samples/);
    assert.equal(await read(502), 'Traffic could not be read: HTTP 502');
    assert.equal(await read({ success: false, error: 'Connection error' }), 'Traffic could not be read: Connection error');
    const samples = { success: true, data: { result: [{ metric: { net_host_name: 'ew-p1-leaf-1', interface: 'swp10' }, value: [EPOCH + 2, '200000000000'] }] } };
    assert.match(await read(samples), /1 measured pairs/);
    page.site.signedOut = true;
    assert.equal(await read(samples), 'Traffic could not be read: signed out');
});

// ---------- the panel ----------
const bgp = (device, neighbor, port, state, health, asn) => ({ device, vrf: 'default', neighbor: neighbor + '(' + port + ')', interface: port, state, health, asn });
const ANALYSES = {
    hardware: { generated_at: EPOCH - 720, rows: [{ device: 'ew-p1-leaf-1', health: 'WARNING' }] },
    bgp: { generated_at: EPOCH - 10800, rows: [bgp('ew-p1-leaf-1', 'ew-p1-spine-1', 'swp10', 'Established', 'OK', 65001),
        bgp('ew-p1-leaf-1', 'ew-p1-spine-2', 'swp20', 'Idle', 'CRITICAL', 65002), bgp('ew-p1-spine-1', 'ew-p1-leaf-1', 'swp10', 'Established', 'OK', 65101)] },
    assets: { success: true, rows: [{ device_name: 'ew-p1-leaf-1', role: 'leaf', uptime: 'up-3-days' }] },
};

test('findings stand in the panel with their report and their own age, and change neither the drawing nor the tour', async () => {
    const plain = await open(fabric(), { search: '?device=ew-p1-leaf-1' });
    assert.match(plain.text('panel-body'), /No analysis covers this device/);
    const page = await open(fabric(), { search: '?device=ew-p1-leaf-1', documents: ANALYSES });
    const list = page.$('panel-body').querySelectorAll('.findings li').map((item) => {
        const link = item.querySelector('a'), age = item.querySelector('small');
        return [item.className, link.textContent, link.href, age.textContent, age.classList.contains('aged')];
    });
    assert.deepEqual(list, [
        ['crit', 'BGP: 1 critical of 2 sessions', '/monitor-results/bgp-analysis.html', '3 h 0 min ago', true],
        ['warn', 'Hardware health warning', '/monitor-results/hardware-analysis.html', '12 min ago', false],
    ]);
    const { Role, Uptime, AS, ...facts } = page.facts();
    assert.deepEqual([Role, Uptime, AS, facts['BGP sessions']], ['leaf', '3 days', '65101', '1 up · 1 down · 3 h 0 min ago']);
    assert.match(page.text('panel-body'), /critical · 2 findings/);
    // LLDP and reachability alone make the drawing and the tour.
    assert.equal(page.text('tour-text'), 'No problems');
    assert.equal(page.window.NFATopology3D.stops.length, 0);
    const look = (one) => JSON.stringify([Array.from(one.S.bad), Array.from(one.S.worst), one.text('legend')]);
    assert.equal(look(page), look(plain));
});

test('an operator gets every finding, but no link that ends in "Access denied"', async () => {
    const links = async (role, name) => {
        const page = await open(fabric(), { search: '?device=' + name, documents: ANALYSES, role });
        return page.$('panel-body').querySelectorAll('a').map((link) => link.href);
    };
    const reports = ['/monitor-results/bgp-analysis.html', '/monitor-results/hardware-analysis.html'];
    assert.deepEqual(await links('operator', 'ew-p1-leaf-1'), reports);
    assert.deepEqual(await links('admin', 'ew-p1-leaf-1'), ['/device.html?device=ew-p1-leaf-1', '/console.html?target=ew-p1-leaf-1', ...reports]);
    assert.deepEqual(await links('admin', 'gpu-03'), []);
});

const BUNDLE = missing('ew-p1-leaf-1', 'swp30', 'ew-p1-spine-1', 'swp31');
test('a cable is told with port, speed and status at both ends, and the bad cable of a bundle comes first', async () => {
    const page = await open(fabric(BUNDLE), { search: '?device=ew-p1-spine-1&peer=ew-p1-leaf-1' });
    assert.equal(page.selected(), 'ew-p1-leaf-1 - ew-p1-spine-1');
    assert.deepEqual(page.rows(), [
        ['swp30400Gbps · UP', 'swp31400Gbps · DOWN', 'Missing'],
        ['swp10400Gbps · UP', 'swp10400Gbps · UP', 'Normal'],
        ['swp11400Gbps · UP', 'swp11400Gbps · UP', 'Normal'],
    ]);
    page.press(5, 5);
    await page.wait(1000);
    const edge = page.S.lay.edges.find((e) => e.problem), at = [.3, .4, .5, .6, .7].map((u) => page.project(...V.bezier(edge.p0, edge.c, edge.p1, u)));
    for (const [x, y] of at) {
        page.point('pointermove', x, y);
        await page.wait(50);
        if (page.S.hover?.type === 'edge') break;
    }
    const lines = page.$('tip').children.map((line) => line.textContent);
    assert.deepEqual(lines, ['ew-p1-leaf-1 ↔ ew-p1-spine-1', 'swp30 UP – swp31 DOWN · Missing', 'swp10 UP – swp10 UP · Normal', 'swp11 UP – swp11 UP · Normal']);
});

test('Path trace takes names, addresses and serial numbers', async () => {
    const page = await open(fabric());
    page.click(page.$('btn-trace'));
    const go = () => page.button('Trace physical path'), fields = () => page.$('panel-body').querySelectorAll('input.field').slice(0, 2);
    assert.ok(go().disabled);
    page.type(fields()[0], '10.0.0.17');
    page.type(fields()[1], 'gpu-0');
    assert.ok(go().disabled, 'gpu-0 is eight devices');
    page.type(fields()[1], 'SN1019');
    assert.ok(!go().disabled);
    page.click(go());
    assert.equal(page.selected(), 'gpu-01 > gpu-04');
    assert.deepEqual(fields().map((field) => field.value), ['gpu-01', 'gpu-04']);
    page.click(page.button('Swap'));
    assert.equal(page.selected(), 'gpu-04 > gpu-01');
    assert.equal(page.location.search, '?device=gpu-04&to=gpu-01');
    // Another device in a field: the path below belongs to the two named here, or it goes.
    page.type(fields()[0], 'gpu-07');
    fields()[0].blur();
    assert.equal(page.selected(), 'gpu-07 > gpu-01');
    page.type(fields()[0], 'nobody');
    fields()[0].blur();
    assert.equal(page.selected(), '');
    assert.equal(page.$('panel-body').querySelector('.path-results'), null);
});

// ---------- links to a view ----------
test('the address selects a device, a link or a path in any case, and says what it does not find', async () => {
    const seen = async (search, options) => {
        const page = await open(fabric(), { search, ...options });
        return [page.selected(), page.text('notice').replace('×', ''), page];
    };
    const cases = [
        ['?device=GPU-03', 'gpu-03', ''],
        ['?device=ew-p1-leaf-1&peer=EW-P1-SPINE-2', 'ew-p1-leaf-1 - ew-p1-spine-2', ''],
        ['?device=gpu-01&to=gpu-04', 'gpu-01 > gpu-04', ''],
        ['?device=nobody', '', 'nobody is not on this map.'],
        ['?device=gpu-01&to=nobody', 'gpu-01', 'nobody is not on this map.'],
        ['?device=gpu-01&peer=fe-spine-1', 'gpu-01', 'gpu-01 and fe-spine-1 share no cable on this map.'],
        ['?fabric=nowhere&rail=9', '', 'This map has no fabric nowhere and no rail 9.'],
    ];
    for (const [search, selected, notice] of cases) assert.deepEqual((await seen(search)).slice(0, 2), [selected, notice], search);
    const [, , page] = await seen('?fabric=ew-p1&rail=2&health=lldp');
    assert.deepEqual(['scope', 'rail', 'health'].map((id) => page.$(id).value), ['block:EW-P1', '2', 'lldp']);
    assert.ok(page.S.lay.nodes.every((n) => n.shared || /^ew-p1-(spine-\d|leaf-2)$/.test(n.name)));
});

test('whoever asks for a device sees it: the filters that hide it go, but not what was saved', async () => {
    const saved = JSON.stringify({ endpoints: false, problems: false });
    const page = await open(fabric(), { search: '?device=gpu-03&fabric=fe&problems=1', storage: { [STORED]: saved } });
    assert.equal(page.selected(), 'gpu-03');
    assert.ok(page.$('opt-endpoints').checked && page.$('opt-problems').checked);
    assert.equal(page.store[STORED], saved);
    // Choosing one of them saves that one, not what the link asked for.
    page.click(page.$('opt-endpoints'));
    page.click(page.$('opt-endpoints'));
    assert.deepEqual(JSON.parse(page.store[STORED]), { endpoints: true, problems: false });
    const hidden = await open(fabric(), { search: '?device=fe-leaf-1&fabric=EW-P1' });
    assert.deepEqual([hidden.selected(), hidden.$('scope').value], ['fe-leaf-1', '']);
});

test('a link opened before the first scan is followed when the map arrives', async () => {
    const page = await open({ nodes: [], links: [] }, { search: '?device=gpu-03&fabric=EW-P1' });
    assert.match(page.text('message'), /no devices yet/);
    assert.equal(page.text('tour-text'), 'Problems');
    page.site.data = fabric();
    await page.wait(REFRESH);
    assert.deepEqual([page.selected(), page.$('scope').value, page.text('message'), page.text('notice')], ['gpu-03', 'block:EW-P1', '', '']);
});

test('the address follows what is looked at, and Copy link copies it', async () => {
    const page = await open(fabric(BUNDLE), { search: '?token=1' });
    page.press(...page.where('gpu-03'));
    assert.equal(page.location.search, '?token=1&device=gpu-03');
    page.choose('scope', 'block:EW-P1');
    page.click(page.$('opt-problems'));
    assert.equal(page.location.search, '?token=1&device=gpu-03&fabric=EW-P1&problems=1');
    page.click(page.$('btn-link'));
    await page.wait(50);
    assert.equal(page.said.at(-1), 'copied https://nfa.test/topology/v3.html?token=1&device=gpu-03&fabric=EW-P1&problems=1');
    assert.equal(page.text('btn-link'), 'Copied');
    await page.wait(2000);
    assert.equal(page.text('btn-link'), 'Copy link');
    page.click(page.$('legend').querySelector('.missing'));
    assert.equal(page.location.search, '?token=1&fabric=EW-P1&problems=1');
    page.key('n');
    assert.equal(page.location.search, '?token=1&fabric=EW-P1&problems=1&device=ew-p1-leaf-1&peer=ew-p1-spine-1');
    page.key('Escape');
    assert.equal(page.location.search, '?token=1&fabric=EW-P1&problems=1');
});

// ---------- problems and changes ----------
const TWO = [unexpected('ew-p1-leaf-1', 'swp40', 'fe-leaf-1', 'swp40'), missing('fe-leaf-2', 'swp30', 'fe-spine-2', 'swp30')];
test('problems outside the chosen fabric are counted, and a bad cable that leads out of it is drawn', async () => {
    const page = await open(fabric(...TWO));
    assert.equal(page.text('tour-text'), '2 problems');
    page.choose('scope', 'block:EW-P2');
    assert.equal(page.text('tour-text'), 'No problems here · 2 elsewhere');
    assert.ok(page.$('btn-next').disabled);
    page.choose('scope', 'block:EW-P1');
    assert.equal(page.text('tour-text'), '1 problem · 1 elsewhere');
    assert.match(page.text('status'), /^6 switches/, 'the far end is a guest');
    page.key('n');
    await page.wait(2500);
    assert.equal(page.selected(), 'ew-p1-leaf-1 - fe-leaf-1');
    assert.equal(page.text('tour-text'), 'Problem 1 of 1 · 1 elsewhere');
    assert.match(page.text('panel-body'), /fe-leaf-1 belongs to fe, outside this view/);
    assert.ok(page.shown('fe-leaf-1'), 'both ends are in the window');
    page.choose('scope', '');
    assert.match(page.text('tour-text'), /^Problem [12] of 2$/);
});

test('a row of the problem list is a stop of the tour, in the part of the drawing the list leaves free', async () => {
    const page = await open(fabric(...TWO));
    page.choose('scope', 'block:EW-P2');
    page.click(page.$('tour-text'));
    assert.equal(page.$('tour-text').attrs['aria-pressed'], 'true');
    const rows = () => page.$('stage').querySelectorAll('.nfa-lists tbody tr');
    assert.deepEqual(rows().map((row) => row.children[1].textContent).sort(), ['ew-p1-leaf-1 : swp40', 'fe-leaf-2 : swp30']);
    page.click(rows().find((row) => row.children[1].textContent.startsWith('fe-leaf-2')));
    await page.wait(2500);
    assert.equal(page.selected(), 'fe-leaf-2 - fe-spine-2');
    assert.equal(page.$('scope').value, '', 'the filter that hid it is off');
    assert.match(page.text('tour-text'), /^Problem \d of 2$/);
    assert.equal(page.canvas.getBoundingClientRect().height, HEIGHT - SHEET - 12);
    assert.ok(page.shown('fe-leaf-2') && page.shown('fe-spine-2'));
    assert.ok(page.$('panel').classList.contains('open'));
    // Changes take the place of the problems, a new scan refreshes them.
    page.click(page.$('btn-changes'));
    assert.deepEqual(['tour-text', 'btn-changes'].map((id) => page.$(id).attrs['aria-pressed']), ['false', 'true']);
    assert.equal(rows().length, 0);
    const at = EPOCH + 60;
    page.site.data = { ...fabric(...TWO), generatedEpoch: at, changes: { since: EPOCH - 300, previous: EPOCH - 300,
        events: [{ at, a: 'fe-leaf-2', aPort: 'swp30', b: 'fe-spine-2', bPort: 'swp30', from: 'ok', to: 'missing' }] } };
    await page.wait(REFRESH);
    assert.equal(page.text('btn-changes'), 'Changes 1');
    assert.equal(rows().length, 1);
});

test('the list turns the health layer on that shows what was picked', async () => {
    const page = await open(fabric(...TWO), { search: '?health=reach' });
    assert.equal(page.text('tour-text'), 'No problems');
    page.click(page.$('tour-text'));
    page.click(page.$('stage').querySelector('.nfa-lists tbody tr'));
    assert.equal(page.$('health').value, 'both');
    assert.match(page.text('tour-text'), /^Problem \d of 2$/);
});

// ---------- search and keyboard ----------
test('the search finds names, addresses and serial numbers, and says how many more there are', async () => {
    const page = await open(fabric());
    const field = page.$('search'), hits = () => page.$('hits').children.map((node) => node.textContent);
    page.type(field, '10.0.0.');
    assert.equal(hits().length, 13);
    assert.equal(hits().at(-1), '12 more');
    page.key('ArrowDown');
    const marked = page.$('hits').querySelector('.at').firstChild.textContent;
    page.key('Enter');
    assert.equal(page.selected(), marked);
    assert.ok(!page.$('hits').classList.contains('open'));
    page.type(field, 'sn1018');
    assert.deepEqual(hits(), ['gpu-03SN1018']);
    page.type(field, 'nobody');
    assert.match(hits().join(), /No device/);
    page.key('Enter');
    page.key('Escape');
    assert.deepEqual([field.value, page.selected()], ['', marked], 'Escape leaves the search, not the panel');
});

test('N, P and F work after a drop-down or a check box was used, and never while something is typed', async () => {
    const page = await open(fabric(...TWO));
    page.choose('health', 'lldp');
    assert.equal(page.focused(), page.$('health'));
    assert.ok(page.key('n').defaultPrevented, 'the drop-down does not look for a choice with N');
    const first = page.selected();
    assert.match(page.text('tour-text'), /^Problem 1 of 2/);
    page.click(page.$('opt-problems'));
    page.key('n');
    assert.match(page.text('tour-text'), /^Problem 2 of 2/);
    page.key('p');
    assert.equal(page.selected(), first);
    const near = goalOf(page);
    page.key('f');
    assert.notEqual(goalOf(page), near);
    page.type(page.$('search'), 'fe');
    for (const key of ['n', 'p', 'f', '/']) assert.ok(!page.key(key).defaultPrevented);
    assert.equal(page.selected(), first);
    page.$('search').blur();
    page.key('/');
    assert.equal(page.focused(), page.$('search'));
    // A row of the list has the keyboard, its filter field does not count as "nothing typed".
    page.click(page.$('tour-text'));
    page.$('stage').querySelector('.nfa-lists tbody button').focus();
    page.key('n');
    assert.notEqual(page.selected(), first);
    const second = page.selected();
    page.$('stage').querySelector('.nfa-lists input').focus();
    page.key('n');
    assert.equal(page.selected(), second);
});

test('Escape closes one thing at a time: the list, the panel, the highlighted state', async () => {
    const page = await open(fabric(...TWO));
    page.click(page.$('legend').querySelector('.missing'));
    assert.equal(page.S.filter, 'missing');
    page.key('Escape');
    assert.equal(page.S.filter, null);
    page.key('n');
    page.click(page.$('tour-text'));
    const open_ = () => [!!page.window.lists.kind, page.$('panel').classList.contains('open')];
    assert.deepEqual(open_(), [true, true]);
    page.key('Escape');
    assert.deepEqual(open_(), [false, true]);
    page.key('Escape');
    assert.deepEqual(open_(), [false, false]);
    // With the keyboard in the list it is the same one step.
    page.key('n');
    page.click(page.$('tour-text'));
    page.$('stage').querySelector('.nfa-lists tbody button').focus();
    page.key('Escape');
    assert.deepEqual(open_(), [false, true]);
});
