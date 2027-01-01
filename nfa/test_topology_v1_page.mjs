// Topology v1 (html/topology/main.html), used the way a person uses it. The
// page's own markup and scripts run with the real Cytoscape (headless) and the
// real rules (v2-layout.js, map-tools.js, map-lists.js), in as much of a
// browser as they need: a click goes to the button of the page, a scan comes
// out of topology.js, and time passes only when a test lets it.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const file = name => readFileSync(new URL('../html/topology/' + name, import.meta.url), 'utf8');
const MAIN = file('main.html');
const LIBRARY = new vm.Script(file('cytoscape.min.js'), { filename: 'cytoscape.min.js' });
// In the order in which the page asks for them
const SCRIPTS = [...MAIN.matchAll(/<script src="([\w-]+\.js)">/g)].map(match => match[1])
    .filter(name => !/^(cytoscape|dagre)/.test(name))
    .map(name => new vm.Script(file(name), { filename: name }));
const BODY = MAIN.slice(MAIN.indexOf('<body>') + 6, MAIN.indexOf('</body>'));
const STORAGE_KEY = 'nfa_topology_v1';
const START = 1_800_000_000;            // the clock of the tests, in seconds
const TOOLBAR = 78;

// ---------- a browser ----------
const settle = () => new Promise(done => setImmediate(done));

class Style {
    set cssText(text) {
        text.split(';').map(part => part.split(/:(.*)/s)).filter(part => part.length > 1).forEach(([name, value]) => {
            this[name.trim().replace(/-(\w)/g, (all, letter) => letter.toUpperCase())] = value.trim();
        });
    }
    removeProperty(name) { delete this[name]; }
}

class Element {
    constructor(page, tag) {
        Object.assign(this, { page, tag, parent: null, nodes: [], attributes: {}, listeners: {}, dataset: {}, style: new Style(), scrollTop: 0, value: '', checked: false, disabled: false });
    }
    get children() { return this.nodes.filter(node => node instanceof Element); }
    get options() { return this.children; }
    get id() { return this.attributes.id || ''; }
    set id(id) { this.attributes.id = id; }
    get title() { return this.attributes.title || ''; }
    set title(title) { this.attributes.title = title; }
    get hidden() { return 'hidden' in this.attributes; }
    set hidden(on) { if (on) this.attributes.hidden = ''; else delete this.attributes.hidden; }
    get className() { return this.attributes.class || ''; }
    set className(names) { this.attributes.class = names; }
    get classList() {
        const names = new Set(this.className.split(/\s+/).filter(Boolean));
        const keep = () => { this.className = [...names].join(' '); };
        return {
            contains: name => names.has(name),
            add: name => { names.add(name); keep(); },
            remove: name => { names.delete(name); keep(); },
            toggle: (name, on = !names.has(name)) => { if (on) names.add(name); else names.delete(name); keep(); return on; }
        };
    }
    get textContent() { return this.nodes.map(node => (node instanceof Element ? node.textContent : node)).join(''); }
    set textContent(text) { this.replaceChildren(...(text === '' ? [] : [String(text)])); }
    // The sheet with the lists is the only thing whose height matters
    get offsetHeight() { return this.classList.contains('nfa-lists') ? 180 : 20; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
    removeAttribute(name) { delete this.attributes[name]; }
    append(...nodes) {
        nodes.flatMap(node => (node.tag === '#fragment' ? node.nodes.splice(0) : [node])).forEach(node => {
            if (node instanceof Element) { node.remove(); node.parent = this; }
            this.nodes.push(node instanceof Element ? node : String(node));
        });
    }
    appendChild(node) { this.append(node); return node; }
    removeChild(node) { node.remove(); return node; }
    replaceChildren(...nodes) { this.children.forEach(child => { child.parent = null; }); this.nodes = []; this.append(...nodes); }
    remove() { if (this.parent) this.parent.nodes = this.parent.nodes.filter(node => node !== this); this.parent = null; }
    contains(node) { for (let at = node; at; at = at.parent) if (at === this) return true; return false; }
    all() { return this.children.flatMap(child => [child, ...child.all()]); }
    matches(selector) {
        const own = (element, part) => [...part.matchAll(/([.#]?)([\w-]+)/g)].every(([, kind, name]) =>
            (kind === '.' ? element.classList.contains(name) : kind === '#' ? element.id === name : element.tag === name));
        const parts = selector.trim().split(/\s+/);
        if (!own(this, parts.pop())) return false;
        for (let at = this.parent; at && parts.length; at = at.parent) if (own(at, parts[parts.length - 1])) parts.pop();
        return !parts.length;
    }
    querySelectorAll(selector) { return this.all().filter(element => element.matches(selector)); }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    closest(selector) { for (let at = this; at; at = at.parent) if (at.matches(selector)) return at; return null; }
    addEventListener(type, run) { (this.listeners[type] = this.listeners[type] || []).push(run); }
    getBoundingClientRect() { return { left: 0, top: this.id === 'stage' ? TOOLBAR : 0, width: 160, height: 90 }; }
    getContext() { return this.page.context2d(this); }
    scrollIntoView() {}
    select() {}
    focus() { this.page.document.activeElement = this; this.fire('focus'); }
    click() {
        if (this.disabled) return null;
        const event = this.fire('click');
        if (this.attributes.type === 'checkbox') { this.checked = !this.checked; this.fire('change'); }
        return event;
    }
    fire(type, more = {}) {
        const event = { type, target: this, prevented: false, stopped: false, ...more,
            preventDefault() { event.prevented = true; }, stopPropagation() { event.stopped = true; } };
        for (let at = this; at && !event.stopped; at = at.parent) {
            event.currentTarget = at;
            const inline = at.attributes['on' + type];
            if (inline && this.page.run(`(function (event) { ${inline} })`).call(at, event) === false) event.preventDefault();
            (at.listeners[type] || []).forEach(run => run.call(at, event));
        }
        if (!event.stopped) (this.page.document.listeners[type] || []).forEach(run => run(event));
        return event;
    }
}

// The body of the page as a tree of elements
function build(page) {
    const body = new Element(page, 'body');
    let at = body;
    const token = /<!--[^]*?-->|<(script|style)\b[^]*?<\/\1>|<\/(\w+)>|<(\w+)((?:"[^"]*"|[^">])*)>|([^<]+)/g;
    for (const [, , end, tag, attributes, text] of BODY.matchAll(token)) {
        if (text) at.nodes.push(text);
        else if (end) at = at.parent;
        else if (tag) {
            const element = new Element(page, tag);
            for (const [, name, value = ''] of attributes.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) {
                element.attributes[name] = value;
                if (name.startsWith('data-')) element.dataset[name.slice(5)] = value;
            }
            element.style.cssText = element.attributes.style || '';
            element.checked = 'checked' in element.attributes;
            element.value = element.attributes.value || '';
            at.append(element);
            if (tag !== 'input') at = element;
        }
    }
    return body;
}

// Timers, frames and the date: `pass` lets time go by, with everything that is
// due in it. In a long time only its last frames are drawn.
function makeClock() {
    const due = new Map();
    let next = 1, drawnFrom = 0;
    const clock = {
        now: START * 1000,
        set: (run, ms = 0, every = 0) => {
            const at = clock.now + Math.max(0, Number(ms) || 0);
            due.set(next, { run: () => run(), at: ms > 0 && ms < 20 ? Math.max(at, drawnFrom) : at, every });
            return next++;
        },
        frame: run => clock.set(() => run(clock.now), 16),
        clear: id => { due.delete(id); },
        async pass(ms) {
            const end = clock.now + ms;
            drawnFrom = end - 1500;
            for (;;) {
                await settle();
                let id = 0;
                due.forEach((timer, key) => { if (timer.at <= end && (!id || timer.at < due.get(id).at)) id = key; });
                if (!id) break;
                const timer = due.get(id);
                clock.now = Math.max(clock.now, timer.at);
                if (timer.every) timer.at += timer.every; else due.delete(id);
                timer.run();
            }
            clock.now = end;
            await settle();
        }
    };
    return clock;
}

const storage = (initial = {}) => {
    const values = new Map(Object.entries(initial));
    return { values, getItem: key => (values.has(key) ? values.get(key) : null), setItem: (key, value) => { values.set(key, String(value)); }, removeItem: key => { values.delete(key); } };
};

/**
 * The page, opened at `address` by somebody with `role`. `data` is what
 * topology.js holds; a number is the HTTP status it is answered with instead,
 * 'silence' is a server that does not answer.
 */
async function open(data, { address = '', role = 'admin', kept = storage(), size = [1366, 690], font = Promise.resolve(), server = {} } = {}) {
    const clock = makeClock();
    const page = {
        clock, kept, size, opened: [], copied: [], asked: [], logins: 0, posts: [], drawings: new Map(),
        server: { topology: data, collection: { max_age_seconds: 1800 }, locations: { locations: {} }, config: 'rules: []\n', job: null, ...server },
        run: code => vm.runInContext(code, context)
    };
    // What a canvas shows since it was cleared the last time
    page.context2d = canvas => {
        const drawn = [];
        page.drawings.set(canvas, drawn);
        const context2d = { font: '', fillStyle: '', strokeStyle: '', measureText: text => ({ width: text.length * 5.6 }) };
        ['setTransform', 'setLineDash', 'beginPath', 'arc', 'stroke', 'fillRect', 'save', 'restore', 'translate', 'rotate', 'clearRect', 'fillText'].forEach(name => {
            context2d[name] = (...values) => {
                if (name === 'clearRect') drawn.length = 0;
                else drawn.push({ name, values, font: context2d.font, fill: context2d.fillStyle, stroke: context2d.strokeStyle });
            };
        });
        canvas.getContext = () => context2d;
        return context2d;
    };
    const answer = (value, status = 200) => ({
        ok: status === 200, status,
        headers: { get: name => (name === 'Date' ? new Date(clock.now).toUTCString() : name === 'Last-Modified' ? new Date(START * 1000).toUTCString() : null) },
        text: async () => value, json: async () => JSON.parse(typeof value === 'string' ? value : JSON.stringify(value))
    });
    const reply = value => (typeof value === 'number' ? answer('{}', value) : answer(value));
    const fetch = async (url, options = {}) => {
        const path = String(url).split('?')[0];
        const { server } = page;
        if (path === 'topology.js') {
            if (server.topology === 'silence') return new Promise((done, fail) => { options.signal.addEventListener('abort', () => fail(new Error('aborted'))); });
            return typeof server.topology === 'number' ? reply(server.topology) : answer('var topologyData = ' + JSON.stringify(server.topology) + ';\n');
        }
        if (path === '/monitor-results/.nfa-current.json') return reply(server.collection);
        if (path === '/inventory-api.sh') return reply(server.locations);
        if (options.method === 'POST') page.posts.push([path, options.body && JSON.parse(options.body)]);
        if (path === '/edit-config') return answer(options.method === 'POST' ? { success: true, revision: 'r2' } : { success: true, content: server.config, revision: 'r1' });
        if (path === '/trigger-lldp') return answer(options.method === 'POST' ? { status: 'started', token: 'a'.repeat(32) } : { token: 'a'.repeat(32), ...server.job });
        return answer('', 404);
    };

    const document = {
        listeners: {}, activeElement: null, fullscreenElement: null, head: new Element(page, 'head'), body: null,
        fonts: { load: () => font, ready: font },
        createElement: tag => new Element(page, tag),
        createDocumentFragment: () => new Element(page, '#fragment'),
        getElementById: id => document.body.all().find(element => element.id === id) || null,
        querySelector: selector => document.body.querySelector(selector),
        querySelectorAll: selector => document.body.querySelectorAll(selector),
        addEventListener: (type, run) => { (document.listeners[type] = document.listeners[type] || []).push(run); },
        execCommand: () => true
    };
    page.document = document;
    const location = {
        pathname: '/topology/main.html', search: address, hash: '',
        get href() { return 'https://nfa.example' + this.pathname + this.search + this.hash; }
    };
    const NFAAuth = { isAdmin: () => role === 'admin', checkWithRetry: async () => true, redirectToLogin: () => { page.logins++; } };
    const window = {
        innerWidth: size[0], innerHeight: size[1] + TOOLBAR, devicePixelRatio: 1, listeners: {}, NFAAuth, location,
        addEventListener: (type, run) => { (window.listeners[type] = window.listeners[type] || []).push(run); },
        open: url => { page.opened.push(url); },
        nfaConfirm: (title, message, yes, options) => { page.asked.push({ title, yes, options }); }
    };
    const editor = (container, { value }) => ({ getValue: () => value, setValue: text => { value = text; }, setSize() {}, type: text => { value = text + value; } });
    const context = vm.createContext({
        NFAAuth, URLSearchParams, AbortController, fetch, location, localStorage: kept, sessionStorage: storage(),
        console: { log() {}, warn() {}, error() {} }, CodeMirror: editor, cytoscapeDagre: {},
        history: { state: null, replaceState: (state, title, url) => { location.search = new URL(url, location.href).search; } },
        navigator: { clipboard: { writeText: async text => { page.copied.push(text); } } },
        Path2D: class { constructor() { this.ends = []; } moveTo(...at) { this.ends.push([at]); } lineTo(...at) { this.ends.at(-1).push(at); } },
        setTimeout: clock.set, clearTimeout: clock.clear, setInterval: (run, ms) => clock.set(run, ms, ms), clearInterval: clock.clear
    });
    page.run('globalThis').self = page.run('globalThis');
    page.run('Date').now = () => clock.now;
    // The library looks for a window to see whether there is a browser: here is none yet
    LIBRARY.runInContext(context);
    const library = context.cytoscape;
    context.cytoscape = options => {
        const cy = library(Object.assign(options, { container: undefined, headless: true, styleEnabled: true }));
        cy.width = () => page.size[0];
        cy.height = () => page.size[1];
        const middle = end => edge => ({ ...edge[end]().position() });
        Object.assign(cy.renderer(), { getSourceEndpoint: middle('source'), getTargetEndpoint: middle('target'), getControlPoints: () => null });
        return cy;
    };
    context.cytoscape.use = () => {};
    Object.assign(context, { window, document, requestAnimationFrame: clock.frame, cancelAnimationFrame: clock.clear, nfaConfirm: window.nfaConfirm });
    document.body = build(page);
    SCRIPTS.forEach(script => script.runInContext(context));
    for (const [, code] of BODY.matchAll(/<script>([^]*?)<\/script>/g)) page.run(code);
    document.listeners.DOMContentLoaded.forEach(run => run());
    await clock.pass(400);

    // ---------- what a person does and sees ----------
    const get = page.get = id => document.getElementById(id);
    Object.defineProperty(page, 'cy', { get: () => page.run('cy') });
    // What the style sheets hide until it has a class of its own
    const opened = { 'modal-overlay': 'show', 'search-results': 'show', 'nfa-lists': 'open' };
    page.shown = element => {
        for (let at = element; at; at = at.parent) {
            if (at.hidden || at.style.display === 'none') return false;
            if (Object.keys(opened).some(name => at.classList.contains(name) && !at.classList.contains(opened[name]))) return false;
        }
        return !!element;
    };
    page.text = id => (page.shown(get(id)) ? get(id).textContent.trim() : '');
    page.button = label => document.querySelectorAll('button').concat(document.querySelectorAll('.context-menu-item'))
        .find(button => page.shown(button) && button.textContent.trim().replace(/\s+/g, ' ').startsWith(label));
    page.press = async label => { const button = page.button(label); assert.ok(button, 'there is a button ' + label); button.click(); await clock.pass(400); };
    page.toggle = async id => { get(id).click(); await clock.pass(400); };
    page.key = async key => { (document.activeElement || document.body).fire('keydown', { key }); await clock.pass(400); };
    page.node = name => page.cy.nodes().filter(node => node.data('label') === name);
    // Plain lists: those of the library belong to the page
    page.nodes = () => Array.from(page.cy.nodes().toArray());
    page.edges = () => Array.from(page.cy.edges().toArray());
    page.visible = () => page.nodes().filter(node => node.style('display') !== 'none').map(node => node.data('label'));
    page.lines = () => page.edges().filter(edge => edge.style('display') !== 'none').map(edge => [edge.data('srcDevice'), edge.data('tgtDevice')].join(' - '));
    page.selected = () => page.nodes().concat(page.edges()).filter(one => one.selected()).map(one => one.data('label') || [one.data('srcDevice'), one.data('tgtDevice')].join(' - '));
    page.places = () => Object.fromEntries(page.nodes().map(node => [node.data('label'), { ...node.position() }]));
    page.legend = () => Object.fromEntries(document.querySelectorAll('.legend-item').filter(page.shown)
        .map(item => [item.dataset.type, Number(item.querySelector('.count').textContent.replace(/\D/g, '')) || 0]));
    page.legendButton = type => document.querySelectorAll('.legend-item').find(item => item.dataset.type === type);
    // Where the device is on the screen
    page.at = name => { const { x, y } = page.node(name).renderedPosition(); return [Math.round(x), Math.round(y)]; };
    page.inView = name => { const [x, y] = page.at(name); return x >= 0 && y >= 0 && x <= page.size[0] && y <= page.size[1] - page.run('topologyLists.covered'); };
    // What is drawn over the dimmed map, and which device stands where that is
    const over = () => (get('stage').classList.contains('focused') && get('focus-canvas').style.display !== 'none' ? page.drawings.get(get('focus-canvas')) : []);
    const standing = point => (page.nodes().find(node => node.position('x') === point[0] && node.position('y') === point[1]) || page.cy.collection()).data('label');
    page.litIcons = () => Object.fromEntries(over().filter(step => step.name === 'fillText' && step.font.includes('next-font')).map(step => [standing(step.values.slice(1)), step.values[0]]));
    // The devices and the cables that stand out
    page.lit = () => Object.keys(page.litIcons()).sort();
    page.litLines = () => over().filter(step => step.name === 'stroke' && step.values.length).flatMap(step => step.values[0].ends)
        .map(ends => ends.map(standing).sort().join(' - ')).sort();
    page.point = async (name, type, more = '') => {
        const target = name ? `cy.getElementById(${JSON.stringify(name)})` : 'cy';
        page.run(`${target}.emit({ type: '${type}', renderedPosition: { x: 100, y: 100 }, originalEvent: { clientX: 100, clientY: 100, preventDefault() {} } ${more} })`);
        await clock.pass(100);
    };
    page.over = name => page.point('n:' + name, 'mouseover');
    page.out = name => page.point('n:' + name, 'mouseout');
    page.menu = name => page.point('n:' + name, 'cxttap');
    // The library selects what is clicked, a click on the background selects nothing
    page.tap = async name => {
        page.cy.elements(':selected').unselect();
        if (name) page.node(name).select();
        await page.point(name && 'n:' + name, 'tap');
    };
    page.drag = (name, x, y) => {
        const [node] = page.node(name);
        node._private.grabbed = true;
        node.emit('grab');
        node.position({ x: node.position('x') + x, y: node.position('y') + y });
        return async () => { node._private.grabbed = false; node.emit('dragfree'); node.emit('free'); await clock.pass(100); };
    };
    // The next scan, taken by the page itself within a minute
    page.scan = async change => {
        const next = JSON.parse(JSON.stringify(page.server.topology.nodes ? page.server.topology : data));
        change(next);
        next.generatedEpoch = Math.floor(clock.now / 1000);
        next.lldpScanId = String(clock.now);
        page.server.topology = next;
        await clock.pass(60500);
    };
    // Brings a device into the middle, larger or smaller, the way the mouse wheel does
    page.look = (name, zoom) => page.run(`(() => {
        const at = cy.getElementById(${JSON.stringify('n:' + name)}).position();
        cy.viewport({ zoom: ${zoom}, pan: { x: cy.width() / 2 - ${zoom} * at.x, y: cy.height() / 2 - ${zoom} * at.y } });
        cy.emit('scrollzoom');
    })()`);
    page.resize = async (...to) => { page.size = to; page.cy.emit('resize'); await clock.pass(400); };
    page.search = async text => { get('searchInput').focus(); get('searchInput').value = text; get('searchInput').fire('input'); await clock.pass(10); };
    page.hits = () => (page.shown(get('searchResults')) ? get('searchResults').children.map(item => item.textContent) : []);
    page.rows = () => document.querySelectorAll('.nfa-lists tbody tr');
    page.details = () => (page.shown(get('modalBody')) ? get('modalBody').textContent : '');
    return page;
}

// ---------- fabrics ----------
const pad = (number, length = 2) => String(number).padStart(length, '0');
const names = (count, name) => Array.from({ length: count }, (none, index) => name(index + 1));

function fabric({ spines = 2, leaves = 4, servers = 4, server = number => 'gpu-' + pad(number), rule = {} } = {}) {
    const nodes = [];
    const add = (name, layer, more) => { nodes.push({ id: nodes.length, name, icon: 'switch', layerSortPreference: layer, managed: true, matched: true, primaryIP: '10.0.0.' + nodes.length, model: 'SN5600', serial_number: 'MT' + pad(nodes.length, 5), version: '5.19.0', dcimDeviceLink: '/device.html?device=' + name, ...more }); return name; };
    const links = [];
    const cable = (a, aPort, b, bPort, more) => links.push({ id: links.length, srcDevice: a, srcIfName: aPort, tgtDevice: b, tgtIfName: bPort, is_missing: 'no', srcPortStatus: 'UP', tgtPortStatus: 'UP', srcPortSpeed: '400G', tgtPortSpeed: '400G', ...more });
    const top = names(spines, number => add('spine-' + pad(number), 1));
    const middle = names(leaves, number => add('leaf-' + pad(number), 2));
    middle.forEach((leaf, at) => top.forEach((spine, port) => cable(leaf, 'swp' + (51 + port), spine, 'swp' + (at + 1))));
    names(servers, server).forEach((name, at) => {
        add(name, 3, { icon: 'server', managed: false, primaryIP: 'N/A', serial_number: 'N/A', model: 'N/A', version: 'N/A', ...(rule.stagger ? { staggerRow: rule.stagger(name) } : {}) });
        // Two ports to two switches, one side of the rack after the other
        [0, 1].forEach(port => cable(name, 'eth' + port, middle[(Math.floor(at / 8) * 2 + port) % middle.length], 'swp' + (at + 1)));
    });
    return { nodes, links, layerSource: 'config', timestamp: '', generatedEpoch: START, lldpScanId: '1' };
}
const link = (data, a, b) => data.links.find(one => (one.srcDevice === a && one.tgtDevice === b) || (one.srcDevice === b && one.tgtDevice === a));
const device = (data, name) => data.nodes.find(node => node.name === name);
const withProblems = data => {
    link(data, 'leaf-01', 'spine-02').is_missing = 'yes';
    link(data, 'leaf-02', 'spine-01').is_missing = 'no_lldp';
    link(data, 'gpu-01', 'leaf-01').is_missing = 'fail';
    return data;
};

// What is drawn of the devices, in pixels of the screen: the icon, and the name where the form puts it
function boxes(page) {
    const zoom = page.cy.zoom();
    return page.nodes().filter(node => node.style('display') !== 'none').map(node => {
        const { x, y } = node.renderedPosition();
        const form = node.data('form'), font = parseFloat(node.style('font-size')) * zoom;
        const icon = (form === 'beside' ? 8 : 12) * zoom, width = node.data('label').length * 0.52 * font;
        const start = form === 'below' ? x - width / 2 : form === 'rackL' ? x - 26 * zoom - width : x + (form === 'beside' ? 13 : 26) * zoom;
        const line = form === 'below' ? y + 34 * zoom : y;
        return { name: node.data('label'), font, icon: { x1: x - icon, x2: x + icon, y1: y - icon, y2: y + icon }, text: { x1: start, x2: start + width, y1: line - font / 2, y2: line + font / 2 } };
    });
}
const meet = (a, b) => a.x1 < b.x2 && b.x1 < a.x2 && a.y1 < b.y2 && b.y1 < a.y2;
function assertReadable(page, least) {
    const drawn = boxes(page);
    const outside = drawn.filter(({ icon, text }) => Math.min(icon.x1, text.x1) < 0 || icon.y1 < 0 || Math.max(icon.x2, text.x2) > page.size[0] || text.y2 > page.size[1]);
    assert.deepEqual(outside.map(one => one.name), [], 'every device is inside the window');
    assert.ok(Math.min(...drawn.map(one => one.font)) >= least, 'names of ' + Math.min(...drawn.map(one => one.font)).toFixed(1) + ' px');
    drawn.sort((a, b) => a.text.y1 - b.text.y1);
    drawn.forEach((one, index) => {
        for (let next = index + 1; next < drawn.length && drawn[next].text.y1 < one.text.y2; next++) {
            assert.ok(!meet(one.text, drawn[next].text), one.name + ' and ' + drawn[next].name + ' are on top of each other');
        }
        drawn.forEach(other => assert.ok(other === one || !meet(one.icon, other.icon), one.name + ' covers ' + other.name));
    });
    // Each of them has its icon
    assert.equal(page.document.querySelectorAll('.node-icon-overlay').filter(page.shown).length, drawn.length);
}

// ---------- the first view ----------
// The drafted layer file tags every server by the parity of its own number.
const ownNumber = { stagger: name => (Number(name.match(/(\d+)$/)[1]) + 1) % 2 };

test('servers in two shifted lines (drafted layer file) are all in the first view, with icons and readable names', async () => {
    for (const [spines, leaves, servers, least] of [[2, 4, 32, 8.5], [4, 8, 64, 8], [8, 32, 560, 7]]) {
        const page = await open(fabric({ spines, leaves, servers, server: number => 'dgx-' + pad(number, 3), rule: ownNumber }));
        assertReadable(page, least);
        // The even numbers stand lower than their neighbors
        if (servers === 32) assert.ok(page.at('dgx-002')[1] > page.at('dgx-001')[1] && page.at('dgx-003')[1] === page.at('dgx-001')[1]);
    }
});

test('where the rule counts racks, the devices stand in their racks', async () => {
    const data = fabric({ leaves: 8, servers: 32, server: number => 'gpu-' + pad(Math.ceil(number / 8)) + '-' + pad((number - 1) % 8 + 1), rule: { stagger: name => Number(name.slice(4, 6)) % 2 } });
    const page = await open(data);
    assertReadable(page, 6);
    const place = name => page.node(name).position();
    const rack = number => names(8, unit => place(`gpu-${pad(number)}-${pad(unit)}`));
    const middles = [1, 2, 3, 4].map(number => {
        const devices = rack(number);
        // Two columns of four, one pitch between the devices of a column
        assert.equal(new Set(devices.map(at => at.x)).size, 2);
        assert.deepEqual(devices.slice(1, 4).map((at, index) => at.y - devices[index].y), [26, 26, 26]);
        assert.equal(devices[4].y, devices[0].y);
        return (devices[0].x + devices[4].x) / 2;
    });
    assert.deepEqual([...middles].sort((a, b) => a - b), middles);
    // Every other rack stands lower
    assert.ok(place('gpu-01-01').y > place('gpu-02-01').y);
    assert.equal(place('gpu-01-01').y, place('gpu-03-01').y);
});

test('a row with more devices than the window has room for is broken into lines, one that fits is not', async () => {
    const wide = await open(fabric({ leaves: 16, servers: 288, server: number => 'gpu-' + pad(Math.ceil(number / 8)) + '-' + pad((number - 1) % 8 + 1) }));
    assertReadable(wide, 7);
    const lines = new Set(names(288, number => wide.at('gpu-' + pad(Math.ceil(number / 8)) + '-' + pad((number - 1) % 8 + 1))[1]));
    assert.ok(lines.size > 5 && lines.size < 40, lines.size + ' lines');
    // A line holds whole racks
    assert.equal(wide.at('gpu-01-01')[1], wide.at('gpu-01-08')[1]);
    const few = await open(fabric({ leaves: 16, servers: 16 }));
    assertReadable(few, 8.5);
    assert.equal(new Set(names(16, number => few.at('gpu-' + pad(number))[1])).size, 1);
});

test('Horizontal breaks its columns the same way', async () => {
    const page = await open(fabric({ leaves: 16, servers: 288, server: number => 'gpu-' + pad(number, 3) }));
    await page.press('→ Horizontal');
    assertReadable(page, 5);
    assert.ok(page.at('spine-01')[0] < page.at('leaf-01')[0] && page.at('leaf-01')[0] < page.at('gpu-001')[0]);
});

test('the drawing follows the size of the window until somebody moves the view', async () => {
    const page = await open(fabric({ leaves: 8, servers: 64 }));
    await page.resize(900, 500);
    assertReadable(page, 5);
    await page.resize(1800, 900);
    assertReadable(page, 9);
    page.look('leaf-05', 2.2);
    const before = [page.at('leaf-04'), page.places()];
    await page.resize(1000, 600);
    assert.equal(page.cy.zoom(), 2.2);
    assert.deepEqual([page.at('leaf-04'), page.places()], before);
    // Until it is asked for the whole map again
    await page.press('⊞ Fit');
    assert.ok(page.inView('spine-01') && page.inView('gpu-64'));
});

test('without the endpoints the switches have the window for themselves', async () => {
    const page = await open(fabric({ leaves: 16, servers: 288, server: number => 'gpu-' + pad(number, 3) }));
    const name = () => parseFloat(page.node('leaf-01').style('font-size')) * page.cy.zoom();
    const before = name();
    await page.toggle('toggleEndpoints');
    assert.deepEqual(page.visible().length, 18);
    assertReadable(page, 9);
    assert.ok(name() > before);
    await page.toggle('toggleEndpoints');
    assertReadable(page, 6);
});

// ---------- what a device is ----------
test('a managed switch no layer rule names is drawn as a switch, and EndPoint does not hide it', async () => {
    const data = fabric();
    Object.assign(device(data, 'leaf-03'), { icon: 'unknown', matched: false, layerSortPreference: 30 });
    data.nodes.push({ ...device(data, 'gpu-01'), id: 99, name: 'camera-01', icon: 'unknown', matched: false, layerSortPreference: 30 });
    const page = await open(data);
    const color = name => page.document.querySelectorAll('.node-icon-overlay').find(icon => icon.dataset.nodeId === 'n:' + name).querySelector('.icon-fg').style.color;
    assert.equal(color('leaf-03'), color('leaf-01'));
    await page.toggle('toggleEndpoints');
    assert.deepEqual(page.visible().sort(), ['leaf-01', 'leaf-02', 'leaf-03', 'leaf-04', 'spine-01', 'spine-02']);
});

test('before there is a layer rule the cabling says who stands in which row', async () => {
    const data = fabric({ leaves: 8, servers: 16 });
    data.nodes.forEach(node => Object.assign(node, { layerSortPreference: 30, matched: false, icon: 'host' }));
    const page = await open(data);
    const heights = ['spine-01', 'leaf-01', 'gpu-01'].map(name => page.at(name)[1]);
    assert.ok(heights[0] < heights[1] && heights[1] < heights[2], heights.join());
});

test('a switch that was not read is seen on the map, in the tooltip, the legend, the list and Port Details', async () => {
    const quiet = await open(fabric());
    assert.equal('unreachable' in quiet.legend(), false, 'nothing to explain while every switch answers');
    const data = withProblems(fabric());
    device(data, 'leaf-04').unreachable = true;
    const page = await open(data);
    const icon = name => page.document.querySelectorAll('.node-icon-overlay').find(one => one.dataset.nodeId === 'n:' + name).querySelector('.icon-fg').style.color;
    assert.notEqual(icon('leaf-04'), icon('leaf-03'));
    assert.notEqual(page.node('leaf-04').style('color'), page.node('leaf-03').style('color'));
    assert.equal(page.legend().unreachable, 1);
    await page.over('leaf-04');
    assert.match(page.text('tooltip'), /Unreachable/);
    await page.out('leaf-04');
    page.legendButton('unreachable').click();
    assert.deepEqual(page.lit(), ['leaf-04']);
    page.legendButton('unreachable').click();
    await page.menu('leaf-04');
    await page.press('Port Details');
    assert.match(page.details(), /not read in the last LLDP scan/);
    await page.key('Escape');
    // It has no cable with a problem and is one
    await page.toggle('toggleProblems');
    assert.ok(page.visible().includes('leaf-04'));
    await page.press('⚠ Problems');
    assert.equal(page.rows().length, 4);
    assert.match(page.button('⚠ Problems').textContent, /4/);
});

// ---------- a new scan ----------
test('the page takes a new scan by itself, and only what changed changes', async () => {
    const page = await open(fabric({ leaves: 8, servers: 64 }));
    page.look('leaf-03', 1.6);
    await page.drag('gpu-05', 40, 30)();
    await page.menu('gpu-06');
    await page.press('Hide Device');
    await page.menu('leaf-03');
    await page.press('Isolate');
    await page.tap('leaf-03');
    await page.press('⚠ Problems');
    const elements = [...page.nodes(), ...page.edges()], icons = page.document.querySelectorAll('.node-icon-overlay');
    const look = () => ({ zoom: page.cy.zoom(), pan: { ...page.cy.pan() }, places: page.places(), selected: page.selected(), lit: page.lit(),
        hidden: page.visible().includes('gpu-06'), list: page.shown(page.document.querySelector('.nfa-lists')), address: page.run('location').search });
    const before = look();
    assert.deepEqual([before.selected, before.lit.length > 0, before.hidden, before.list], [['leaf-03'], true, false, true]);
    assert.equal(page.rows().length, 0);

    await page.scan(next => { link(next, 'leaf-03', 'spine-01').is_missing = 'yes'; });

    assert.deepEqual(look(), before);
    // One of 144, and the two of the hidden server are not on the map
    assert.deepEqual([page.legend().missing, page.legend().ok], [1, 141]);
    assert.equal(page.rows().length, 1);
    assert.match(page.text('notification'), /1 cable changed/);
    assert.ok([...page.nodes(), ...page.edges()].every((one, index) => one === elements[index]), 'the devices and cables are the same ones');
    assert.ok(page.document.querySelectorAll('.node-icon-overlay').every((one, index) => one === icons[index]), 'no icon is made again');
    // A scan that finds the same cabling says nothing at all
    page.get('notification').textContent = '';
    await page.scan(() => {});
    assert.equal(page.text('notification'), '');
    assert.deepEqual(look(), before);
});

test('devices that come and go are laid out, and the one that is looked at stays where it is', async () => {
    const page = await open(fabric({ leaves: 8, servers: 32 }));
    page.look('leaf-05', 1.6);
    await page.scan(next => {
        next.nodes = next.nodes.filter(node => node.name !== 'leaf-01');
        next.links = next.links.filter(one => ![one.srcDevice, one.tgtDevice].includes('leaf-01'));
        next.nodes.push({ ...device(next, 'leaf-08'), id: 200, name: 'leaf-09' });
        next.links.push({ ...link(next, 'leaf-08', 'spine-01'), id: 900, srcDevice: 'leaf-09', tgtIfName: 'swp9' });
    });
    assert.equal(page.node('leaf-01').length, 0);
    assert.equal(page.node('leaf-09').degree(), 1);
    assert.match(page.text('notification'), /1 device added, 1 device removed/);
    assert.equal(page.document.querySelectorAll('.node-icon-overlay').length, page.cy.nodes().length);
    assert.equal(page.cy.zoom(), 1.6);
    assert.deepEqual(page.at('leaf-05'), [683, 345]);
    // The new one stands in the row, not where it was put for the moment
    assert.equal(page.at('leaf-09')[1], page.at('leaf-08')[1]);
    // Something was picked: then that is what is looked at
    await page.tap('leaf-07');
    const picked = page.at('leaf-07');
    assert.ok(page.inView('leaf-07') && picked[0] !== 683);
    await page.scan(next => { next.nodes = next.nodes.filter(node => node.name !== 'leaf-03'); next.links = next.links.filter(one => ![one.srcDevice, one.tgtDevice].includes('leaf-03')); });
    assert.deepEqual(page.at('leaf-07'), picked);
    await page.press('⊞ Fit');
    assertReadable(page, 8);
});

test('a cable that the next file lists from its other end keeps its place, its selection and its ports', async () => {
    const page = await open(fabric());
    page.run("showLink({ device: 'leaf-02' }, { device: 'spine-01' })");
    const lines = page.lines().length;
    await page.scan(next => {
        ['leaf-02', 'leaf-03'].map(leaf => link(next, leaf, 'spine-01')).forEach(one => {
            [one.srcDevice, one.srcIfName, one.tgtDevice, one.tgtIfName] = [one.tgtDevice, one.tgtIfName, one.srcDevice, one.srcIfName];
        });
    });
    assert.equal(page.lines().length, lines);
    assert.deepEqual(page.selected(), ['spine-01 - leaf-02']);
    assert.deepEqual(page.edges().filter(edge => edge.selected()).map(edge => [edge.source().data('label'), edge.data('srcIfName')]), [['spine-01', 'swp2']]);
    assert.equal(page.text('notification'), '', 'nothing changed in the fabric');
});

test('while a device is dragged the scan waits', async () => {
    const page = await open(fabric());
    const drop = page.drag('leaf-02', 30, 40);
    const held = { ...page.node('leaf-02').position() };
    await page.scan(next => { link(next, 'leaf-01', 'spine-01').is_missing = 'yes'; next.nodes = next.nodes.filter(node => node.name !== 'gpu-04'); next.links = next.links.filter(one => one.srcDevice !== 'gpu-04'); });
    assert.equal(page.legend().missing, 0);
    await drop();
    assert.equal(page.legend().missing, 1);
    assert.equal(page.node('gpu-04').length, 0);
    assert.deepEqual({ ...page.node('leaf-02').position() }, held, 'what was moved by hand stays there');
});

test('under Force a new device stands beside its neighbors, with its icon', async () => {
    const page = await open(fabric());
    await page.press('◎ Force');
    await page.clock.pass(1500);
    const before = page.places();
    await page.scan(next => { next.nodes.push({ ...device(next, 'gpu-04'), id: 50, name: 'gpu-05' }); next.links.push({ ...link(next, 'gpu-04', 'leaf-01'), id: 70, srcDevice: 'gpu-05', tgtIfName: 'swp5' }); });
    const { 'gpu-05': a, ...others } = page.places(), b = others['leaf-01'];
    assert.deepEqual(others, before);
    assert.ok(Math.hypot(a.x - b.x, a.y - b.y) < 100);
    assert.equal(page.document.querySelectorAll('.node-icon-overlay').length, 11);
});

test('a scan that cannot be read leaves the last map and says so', async () => {
    const page = await open(fabric());
    page.server.topology = 502;
    await page.clock.pass(61000);
    assert.equal(page.cy.nodes().length, 10);
    assert.match(page.text('refreshNote'), /HTTP 502.*last valid topology/);
    await page.scan(() => {});
    assert.equal(page.text('refreshNote'), '');
    // Not even the first one can be read
    const none = await open(502);
    assert.match(none.text('cy-message'), /could not be loaded \(HTTP 502\)/);
    none.server.topology = fabric();
    await none.clock.pass(61000);
    assert.equal(none.text('cy-message'), '');
    assertReadable(none, 9);
});

test('an empty map says why it is empty, until there is something on it', async () => {
    const page = await open({ nodes: [], links: [] }, { address: '?device=leaf-02' });
    assert.match(page.text('cy-message'), /no device on the map yet/);
    page.server.topology = fabric();
    await page.clock.pass(61000);
    assert.equal(page.text('cy-message'), '');
    assert.equal(page.visible().length, 10);
    // The same before the first scan, when there is no file. To look for one by hand is no error either
    const first = await open(404);
    assert.match(first.text('cy-message'), /no device on the map yet/);
    for (const [status, said] of [[404, 'There is no LLDP scan yet'], [502, 'Refresh failed: HTTP 502']]) {
        first.server.topology = status;
        await first.run('loadTopology(true)');
        assert.match(first.text('notification'), new RegExp(said));
    }
    // The link the page was opened with is followed now
    assert.deepEqual(page.selected(), ['leaf-02']);
    assert.equal(page.text('stageNote'), '');
    await page.press('⊞ Fit');
    assertReadable(page, 9);
    await page.scan(next => { next.nodes = []; next.links = []; });
    assert.match(page.text('cy-message'), /no device on the map yet/);
});

test('Problems Only on a healthy fabric is no blank page', async () => {
    const page = await open(fabric());
    await page.toggle('toggleProblems');
    assert.equal(page.visible().length, 0);
    assert.match(page.text('cy-message'), /No wiring problem in this scan/);
    await page.toggle('toggleProblems');
    assert.equal(page.text('cy-message'), '');
    assert.equal(page.visible().length, 10);
});

// ---------- what stands out ----------
test('the links of a kind stay highlighted until the legend is clicked again', async () => {
    const page = await open(withProblems(fabric()));
    page.legendButton('missing').click();
    const ends = ['leaf-01', 'spine-02'];
    assert.deepEqual(page.lit(), ends);
    assert.equal(page.legendButton('missing').getAttribute('aria-pressed'), 'true');
    // The pointer on its way over the map
    await page.over('leaf-03');
    await page.out('leaf-03');
    assert.deepEqual(page.lit(), ends);
    page.legendButton('missing').click();
    assert.deepEqual(page.lit(), []);
    assert.equal(page.legendButton('missing').getAttribute('aria-pressed'), 'false');
    // Another kind takes over at once, the background ends it as well
    page.legendButton('missing').click();
    page.legendButton('nolldp').click();
    assert.deepEqual(page.lit(), ['leaf-02', 'spine-01']);
    await page.tap('');
    assert.deepEqual(page.lit(), []);
});

test('the legend counts the lines on the map', async () => {
    const page = await open(withProblems(fabric({ servers: 8 })));
    const count = () => page.legend();
    assert.deepEqual(count(), { ok: 21, missing: 1, nolldp: 1, unexpected: 1 });
    assert.equal(page.lines().length, 24);
    await page.toggle('toggleEndpoints');
    assert.deepEqual(count(), { ok: 6, missing: 1, nolldp: 1, unexpected: 0 });
    assert.equal(page.lines().length, 8);
    assert.match(page.legendButton('unexpected').title, /1 hidden/);
    // Nothing of that kind to point at: no dark map
    page.legendButton('unexpected').click();
    assert.deepEqual(page.lit(), []);
    await page.toggle('toggleEndpoints');
    await page.toggle('toggleProblems');
    assert.deepEqual(count(), { ok: 0, missing: 1, nolldp: 1, unexpected: 1 });
    assert.deepEqual(page.visible().sort(), ['gpu-01', 'leaf-01', 'leaf-02', 'spine-01', 'spine-02']);
    assert.match(page.button('⚠ Problems').textContent, /3/);
});

test('a problem is drawn over the normal links', async () => {
    const page = await open(withProblems(fabric()));
    const height = state => page.edges().filter(edge => edge.data('state') === state).map(edge => Number(edge.style('z-index')));
    const normal = Math.max(...height('ok'));
    for (const state of ['missing', 'nolldp', 'unexpected']) assert.ok(Math.min(...height(state)) > normal, state);
});

test('the pointer on a device lights it and its neighbors, passing over many changes nothing', async () => {
    const page = await open(fabric());
    await page.over('leaf-01');
    assert.deepEqual(page.lit(), ['gpu-01', 'gpu-02', 'gpu-03', 'gpu-04', 'leaf-01', 'spine-01', 'spine-02']);
    assert.match(page.text('tooltip'), /leaf-01.*10\.0\.0\.2/);
    await page.out('leaf-01');
    assert.deepEqual(page.lit(), []);
    assert.equal(page.text('tooltip'), '');
    const drawn = page.drawings.get(page.get('focus-canvas'));
    drawn.length = 0;
    ['leaf-01', 'leaf-02', 'leaf-03', 'leaf-04'].forEach(name => page.run(`cy.getElementById('n:${name}').emit('mouseover'); cy.getElementById('n:${name}').emit('mouseout')`));
    await page.clock.pass(500);
    assert.equal(drawn.length, 0);
});

test('what stands out stays on its devices when the map is laid out again', async () => {
    const page = await open(withProblems(fabric({ servers: 40 })));
    const ends = ['leaf-01', 'spine-02'];
    const where = () => { const places = page.places(); return ends.map(name => places[name]); };
    const choose = (id, value) => async () => {
        await page.menu('spine-02');
        page.get(id).value = value;
        page.get(id).fire('change');
        await page.clock.pass(400);
    };
    page.legendButton('missing').click();
    for (const [what, step, moves = true] of [
        ['Horizontal', () => page.press('→ Horizontal')],
        ['Vertical', () => page.press('↓ Vertical')],
        ['another window', () => page.resize(900, 500)],
        ['without the endpoints', () => page.toggle('toggleEndpoints')],
        ['another layer', choose('node-layer-select', '2')],
        ['another icon', choose('node-icon-select', 'router'), false]
    ]) {
        const before = where();
        await step();
        assert.equal(where().some((at, index) => at.x !== before[index].x || at.y !== before[index].y), moves, what);
        assert.deepEqual([page.lit(), page.litLines()], [ends, ['leaf-01 - spine-02']], what);
    }
    assert.equal(page.litIcons()['spine-02'], page.run('ICON_CHARS.router'));
});

test('Reset and a click on the background end an isolation', async () => {
    const page = await open(fabric());
    for (const end of [() => page.press('⟲ Reset'), () => page.tap('')]) {
        await page.menu('leaf-04');
        await page.press('Isolate');
        await page.over('leaf-02');
        await page.out('leaf-02');
        assert.deepEqual(page.lit(), ['leaf-04', 'spine-01', 'spine-02']);
        await end();
        assert.deepEqual(page.lit(), []);
    }
});

test('the green ring of Focus goes away without a trace', async () => {
    const page = await open(fabric());
    const ring = () => [page.node('leaf-03').style('border-width'), page.node('leaf-03').style('border-color')].join(' ');
    const plain = ring();
    await page.menu('leaf-03');
    page.button('Focus').click();
    await page.clock.pass(100);
    const focused = ring();
    assert.notEqual(focused, plain);
    await page.clock.pass(3000);
    // It is still selected
    assert.notEqual(ring(), focused);
    await page.tap('');
    assert.equal(ring(), plain);
});

test('an icon that is drawn before its font has arrived is drawn again when it is there', async () => {
    let arrive;
    const page = await open(fabric(), { address: '?device=leaf-02&peer=spine-01', font: new Promise(done => { arrive = done; }) });
    const icons = () => page.drawings.get(page.get('focus-canvas'));
    assert.deepEqual(page.lit(), ['leaf-02', 'spine-01']);
    icons().length = 0;
    arrive();
    await page.clock.pass(100);
    assert.deepEqual(page.lit(), ['leaf-02', 'spine-01']);
});

// ---------- clicks ----------
test('a click on a device ends at something this user can see', async () => {
    const admin = await open(fabric());
    await admin.tap('leaf-02');
    assert.deepEqual(admin.opened, ['/device.html?device=leaf-02']);
    assert.equal(admin.details(), '');
    // NFA does not manage the server: there is no page for it
    await admin.tap('gpu-02');
    assert.equal(admin.opened.length, 1);
    assert.match(admin.details(), /gpu-02/);
    await admin.key('Escape');
    assert.equal(admin.details(), '');

    const operator = await open(fabric(), { role: 'operator' });
    await operator.tap('leaf-02');
    assert.deepEqual(operator.opened, []);
    assert.equal(operator.text('modalTitle'), 'leaf-02');
    await operator.key('Escape');
    for (const [page, name, there] of [[admin, 'leaf-02', true], [admin, 'gpu-02', false], [operator, 'leaf-02', false]]) {
        await page.menu(name);
        assert.equal(!!page.button('Open Device'), there, name);
        assert.ok(page.button('Port Details'));
        await page.key('Escape');
    }
});

test('the layers offered in the menu are those of the map, and a choice outlasts the next scan', async () => {
    const data = fabric();
    data.nodes.filter(node => node.icon === 'server').forEach(node => { node.layerSortPreference = 30; });
    const page = await open(data);
    await page.menu('leaf-02');
    const select = page.get('node-layer-select');
    assert.deepEqual([select.options.map(option => option.textContent), String(select.value)], [['1', '2', '30'], '2']);
    select.value = '1';
    select.fire('change');
    await page.clock.pass(400);
    assert.equal(page.at('leaf-02')[1], page.at('spine-01')[1]);
    await page.menu('leaf-03');
    page.get('node-icon-select').value = 'router';
    page.get('node-icon-select').fire('change');
    const color = () => page.document.querySelectorAll('.node-icon-overlay').find(icon => icon.dataset.nodeId === 'n:leaf-03').querySelector('.icon-fg').style.color;
    const router = color();
    await page.scan(next => { link(next, 'leaf-01', 'spine-01').is_missing = 'yes'; next.nodes.push({ ...device(next, 'gpu-04'), id: 50, name: 'gpu-05' }); });
    assert.equal(page.at('leaf-02')[1], page.at('spine-01')[1]);
    assert.equal(color(), router);
});

test('Port Details: what is not known is no error, the speed comes from either end', async () => {
    const data = withProblems(fabric());
    Object.assign(link(data, 'leaf-01', 'spine-01'), { srcPortSpeed: 'N/A', tgtPortSpeed: '800G' });
    Object.assign(link(data, 'leaf-01', 'gpu-02'), { srcPortSpeed: 'N/A', tgtPortSpeed: 'N/A' });
    Object.assign(link(data, 'leaf-01', 'spine-02'), { srcPortStatus: 'DOWN' });
    const page = await open(data, { role: 'operator' });
    await page.tap('leaf-01');
    const row = port => page.get('modalBody').querySelectorAll('tbody tr').find(one => one.children[0].textContent === port).children.map(cell => [cell.textContent, cell.className]);
    assert.deepEqual(row('swp2')[2], ['N/A', '']);
    assert.deepEqual(row('swp52')[1], ['✗ DOWN', 'status-missing']);
    assert.deepEqual(row('swp52')[5], ['✗ Missing', 'status-missing']);
    assert.equal(row('swp1')[5][1], 'status-unexpected');
    // The rows follow the numbers of the ports
    assert.deepEqual(page.get('modalBody').querySelectorAll('tbody tr').map(one => one.children[0].textContent), ['swp1', 'swp2', 'swp3', 'swp4', 'swp51', 'swp52']);
    await page.key('Escape');
    const cable = page.edges().find(edge => edge.data('srcDevice') === 'leaf-01' && edge.data('tgtDevice') === 'spine-01');
    await page.point(cable.id(), 'mouseover');
    assert.match(page.text('tooltip'), /BW: 800G/);
});

test('Port Details stays open over a new scan and shows it', async () => {
    const page = await open(fabric(), { role: 'operator' });
    await page.tap('leaf-01');
    assert.doesNotMatch(page.details(), /Missing/);
    await page.scan(next => { link(next, 'leaf-01', 'spine-01').is_missing = 'yes'; });
    assert.match(page.details(), /✗ Missing/);
    await page.scan(next => { next.nodes = next.nodes.filter(node => node.name !== 'leaf-01'); next.links = next.links.filter(one => ![one.srcDevice, one.tgtDevice].includes('leaf-01')); });
    assert.equal(page.text('modalTitle'), 'leaf-01');
    assert.match(page.details(), /did not find this device any more/);
});

test('names from the network are text, whatever they contain', async () => {
    const name = '<img src=x onerror=alert(1)>';
    const data = withProblems(fabric());
    device(data, 'gpu-01').name = name;
    data.links.forEach(one => { if (one.srcDevice === 'gpu-01') one.srcDevice = name; });
    const page = await open(data);
    await page.over(name);
    await page.tap(name);
    await page.search('<img');
    await page.press('⚠ Problems');
    assert.equal(page.document.body.querySelectorAll('img').length, 0);
    assert.deepEqual(page.hits(), []);
    assert.ok(page.details().includes(name));
    assert.ok(page.document.querySelector('.nfa-lists').textContent.includes(name));
});

// ---------- search ----------
test('the search finds names, addresses and serial numbers, and shows devices that are hidden', async () => {
    const page = await open(withProblems(fabric({ servers: 40, server: number => 'gpu-' + pad(number) })));
    await page.search('gpu');
    assert.equal(page.hits().length, 13);
    assert.equal(page.hits()[12], '28 more');
    await page.search('10.0.0.3');
    assert.ok(page.hits().some(hit => /leaf-02.*10\.0\.0\.3/.test(hit)));
    await page.search('MT00004');
    assert.deepEqual(page.hits(), ['leaf-03MT00004']);
    await page.search('nosuch');
    assert.deepEqual(page.hits(), ['No results']);
    await page.key('Enter');
    assert.deepEqual(page.selected(), []);
    // The arrow keys go through the results, Enter takes one
    await page.search('leaf');
    await page.key('ArrowDown');
    await page.key('ArrowDown');
    await page.key('Enter');
    assert.deepEqual(page.selected(), ['leaf-02']);
    assert.ok(page.inView('leaf-02'));
    assert.deepEqual(page.hits(), []);

    await page.toggle('toggleEndpoints');
    await page.toggle('toggleProblems');
    await page.search('gpu-17');
    await page.key('Enter');
    assert.deepEqual(page.selected(), ['gpu-17']);
    assert.ok(page.visible().includes('gpu-17') && page.inView('gpu-17'));
    assert.deepEqual([page.get('toggleEndpoints').checked, page.get('toggleProblems').checked], [true, false]);
    // ... also one that was hidden by hand
    await page.menu('leaf-04');
    await page.press('Hide Device');
    assert.equal(page.visible().includes('leaf-04'), false);
    await page.search('LEAF-04');
    page.get('searchResults').children[0].click();
    await page.clock.pass(400);
    assert.ok(page.visible().includes('leaf-04'));
});

// ---------- editing and running ----------
test('Edit Order does not throw unsaved text away without asking', async () => {
    const page = await open(fabric());
    const shown = () => page.shown(page.get('configEditorModal'));
    const type = () => page.run('configEditorCM').type('# mine\n');
    const text = () => page.run('configEditorCM').getValue();
    await page.press('⚙ Edit Order');
    page.get('configEditorModal').click();
    assert.equal(shown(), false, 'nothing was typed');

    await page.press('⚙ Edit Order');
    type();
    for (const leave of [async () => page.get('configEditorModal').click(), () => page.press('Cancel'), () => page.key('Escape')]) {
        await leave();
        assert.match(page.asked.pop().title, /Discard/);
        assert.ok(shown());
        assert.equal(text(), '# mine\nrules: []\n');
    }
    // A new scan does not touch it, and the browser asks before the page is left
    await page.scan(next => { link(next, 'leaf-01', 'spine-01').is_missing = 'yes'; });
    assert.equal(text(), '# mine\nrules: []\n');
    const leaving = { prevented: false, preventDefault() { this.prevented = true; } };
    page.run('window').listeners.beforeunload.forEach(run => run(leaving));
    assert.ok(leaving.prevented);

    await page.press('Save');
    assert.deepEqual(page.posts, [['/edit-config', { content: '# mine\nrules: []\n', expected_revision: 'r1' }]]);
    await page.press('Cancel');
    assert.deepEqual([shown(), page.asked.length], [false, 0]);

    await page.press('⚙ Edit Order');
    type();
    await page.key('Escape');
    page.asked.pop().yes();
    assert.equal(shown(), false);
    assert.equal(page.posts.length, 1);
});

test('Run NFA: the new map comes in place, and what is said about a run can be closed', async () => {
    const page = await open(fabric());
    const window = () => page.document.body.children.find(one => one.getAttribute('role') === 'status');
    const box = () => (window() ? window().textContent : '');
    const device = page.nodes()[3];
    page.server.job = { status: 'failure', reason: 'leaf-02: no route to host', attempt: 3 };
    await page.press('▶ Run NFA');
    assert.match(box(), /no route to host/);
    window().querySelector('button').click();
    assert.equal(box(), '');
    await page.clock.pass(120000);
    assert.equal(box(), '');

    const next = fabric();
    link(next, 'leaf-01', 'spine-01').is_missing = 'yes';
    next.generatedEpoch += 60;
    page.server.topology = next;
    page.server.job = { status: 'success' };
    page.get('runLLDPCheck').click();
    await page.clock.pass(400);
    assert.match(box(), /Complete/);
    assert.equal(page.legend().missing, 1);
    assert.equal(page.nodes()[3], device);
    await page.clock.pass(6000);
    assert.equal(box(), '');
    assert.equal(page.text('runLLDPCheckText'), 'Run NFA');
    assert.equal(page.get('runLLDPCheck').disabled, false);
});

// ---------- links, lists, age and session ----------
test('a link opens the page at a device, a cable or the problems', async () => {
    const data = withProblems(fabric());
    const at = async (address, options) => open(data, { address, ...options });
    const address = page => page.run('location').search;
    const one = await at('?device=LEAF-02');
    assert.deepEqual(one.selected(), ['leaf-02']);
    assert.equal(address(one), '?device=leaf-02');
    const cable = await at('?device=SPINE-01&peer=leaf-02&demo=1');
    assert.deepEqual(cable.selected(), ['leaf-02 - spine-01']);
    assert.ok(cable.inView('leaf-02') && cable.inView('spine-01'));
    assert.equal(address(cable), '?device=spine-01&peer=leaf-02&demo=1');
    // This page traces no paths: it shows where one starts
    const path = await at('?device=gpu-01&to=gpu-03');
    assert.deepEqual(path.selected(), ['gpu-01']);
    assert.equal(address(path), '?device=gpu-01&to=gpu-03');
    const gone = await at('?device=leaf-77');
    assert.match(gone.text('stageNote'), /leaf-77 is not on this map/);
    assert.equal(gone.visible().length, 10);
    assert.equal(address(gone), '?device=leaf-77');
    const half = await at('?device=leaf-02&peer=leaf-77');
    assert.match(half.text('stageNote'), /leaf-77 is not on this map/);
    assert.deepEqual(half.selected(), ['leaf-02']);
    const apart = await at('?device=leaf-02&peer=leaf-03');
    assert.match(apart.text('stageNote'), /not cabled to each other/);
    assert.deepEqual(apart.lit(), ['leaf-02', 'leaf-03']);
    const problems = await at('?problems=1');
    assert.equal(problems.get('toggleProblems').checked, true);
    assert.equal(problems.lines().length, 3);
    // Hidden by a choice of this browser: shown all the same
    const hidden = await at('?device=gpu-03', { kept: storage({ [STORAGE_KEY]: '{"endpoints":false}' }) });
    assert.ok(hidden.visible().includes('gpu-03') && hidden.inView('gpu-03'));
    assert.equal(hidden.get('toggleEndpoints').checked, true);
});

test('the address follows what is looked at, and Copy link takes it', async () => {
    const page = await open(withProblems(fabric()), { address: '?demo=1' });
    const address = () => page.run('location').search;
    await page.tap('leaf-03');
    assert.equal(address(), '?demo=1&device=leaf-03');
    await page.press('🔗 Copy link');
    assert.deepEqual(page.copied, ['https://nfa.example/topology/main.html?demo=1&device=leaf-03']);
    assert.match(page.text('notification'), /Copied/);
    await page.toggle('toggleProblems');
    await page.tap('');
    assert.equal(address(), '?demo=1&problems=1');
    await page.toggle('toggleProblems');
    assert.equal(address(), '?demo=1');
});

test('the lists: a row brings its cable into the free part of the map', async () => {
    const data = withProblems(fabric({ leaves: 8, servers: 64 }));
    data.changes = { since: START - 86400, previous: START - 1800, events: [{ at: START, a: 'leaf-01', aPort: 'swp52', b: 'spine-02', bPort: 'swp1', from: 'ok', to: 'missing' }] };
    const page = await open(data, { server: { locations: { success: true, locations: { 'leaf-01': { rack: 'C04', unit: '12' } } } } });
    assert.match(page.button('⚠ Problems').textContent, /3/);
    assert.match(page.button('Δ Changes').textContent, /1/);
    await page.press('⚠ Problems');
    assert.equal(page.get('btn-problems').getAttribute('aria-pressed'), 'true');
    assert.equal(page.rows().length, 3);
    assert.match(page.rows()[0].textContent, /C04 · U12/);
    page.rows()[0].click();
    await page.clock.pass(400);
    assert.deepEqual(page.selected(), ['leaf-01 - spine-02']);
    assert.ok(page.inView('leaf-01') && page.inView('spine-02'));
    assert.deepEqual(page.lit(), ['leaf-01', 'spine-02']);
    await page.press('Δ Changes');
    assert.equal(page.get('btn-problems').getAttribute('aria-pressed'), 'false');
    assert.equal(page.rows().length, 1);
    // Escape takes away one thing at a time
    await page.key('Escape');
    assert.equal(page.shown(page.document.querySelector('.nfa-lists')), false);
    assert.deepEqual(page.lit(), ['leaf-01', 'spine-02']);
    await page.key('Escape');
    assert.deepEqual(page.lit(), []);
});

test('a page that stays open turns old by itself, also when no scan can be read', async () => {
    const page = await open(fabric());
    const time = page.get('topologyTimestamp');
    assert.doesNotMatch(time.textContent, /Old data/);
    page.server.topology = 502;
    await page.clock.pass(39 * 60000);
    assert.equal(time.classList.contains('old'), false);
    await page.clock.pass(2 * 60000);
    assert.match(time.textContent, /Old data · 41 minutes/);
    assert.ok(time.classList.contains('old'));
    // Not even an answer: it is still looked at every minute
    page.server.topology = 'silence';
    for (const minute of [42, 43, 44, 45]) {
        await page.clock.pass(60000);
        assert.match(time.textContent, new RegExp('Old data · ' + minute + ' minutes'));
    }
    assert.match(page.text('refreshNote'), /no answer/);
    await page.scan(() => {});
    await page.clock.pass(60000);
    assert.equal(time.classList.contains('old'), false);
    assert.equal(page.text('refreshNote'), '');
});

test('a session that ended is said, and what was known before is not called current', async () => {
    const page = await open(fabric(), { role: 'operator', server: { locations: { success: true, locations: { 'leaf-01': { rack: 'C04', unit: '12' } } } } });
    await page.tap('leaf-01');
    assert.match(page.details(), /Rack:C04 · U12Conn/);
    page.server.collection = page.server.locations = 401;
    await page.scan(next => { link(next, 'leaf-01', 'spine-01').is_missing = 'yes'; });
    assert.match(page.text('signedOutNote'), /^Signed out: analysis details are not being updated\. Sign in$/);
    assert.match(page.details(), /C04 · U12 \(last known, you are signed out\)/);
    // The map itself is still a new one
    assert.match(page.details(), /✗ Missing/);
    const link_ = page.get('signedOutNote').querySelector('a');
    const click = link_.click();
    assert.deepEqual([page.logins, click.prevented, link_.getAttribute('href'), link_.getAttribute('target')], [1, true, '/login.html', '_top']);

    page.server.collection = { max_age_seconds: 1800 };
    page.server.locations = 503;
    await page.clock.pass(61000);
    assert.equal(page.text('signedOutNote'), '');
    assert.match(page.details(), /C04 · U12 \(last known, the inventory could not be read\)/);
});

// ---------- choices of this browser ----------
test('a browser that has not chosen starts with the names and the endpoints, without the ports', async () => {
    const page = await open(fabric());
    assert.deepEqual(['togglePorts', 'toggleHostnames', 'toggleEndpoints', 'toggleProblems'].map(id => page.get(id).checked), [false, true, true, false]);
    assert.equal(page.visible().length, 10);
    assert.equal(page.edges()[0].style('text-opacity'), '0');
    assert.equal(page.node('leaf-01').style('text-opacity'), '1');
    // The browser must not fill them in from an earlier visit by itself
    for (const id of ['togglePorts', 'toggleHostnames', 'toggleEndpoints', 'toggleProblems']) assert.equal(page.get(id).getAttribute('autocomplete'), 'off', id);
});

test('EndPoint, HostName, Ports and the layout come back the way they were left', async () => {
    const kept = storage();
    const first = await open(fabric(), { kept });
    for (const id of ['toggleEndpoints', 'toggleHostnames', 'togglePorts']) await first.toggle(id);
    await first.press('→ Horizontal');

    const again = await open(fabric(), { kept });
    assert.deepEqual(['togglePorts', 'toggleHostnames', 'toggleEndpoints'].map(id => again.get(id).checked), [true, false, false]);
    assert.equal(again.visible().length, 6);
    assert.equal(again.edges()[0].style('text-opacity'), '1');
    assert.equal(again.node('leaf-01').style('text-opacity'), '0');
    assert.ok(again.button('→ Horizontal').classList.contains('active') && !again.button('↓ Vertical').classList.contains('active'));
    assert.ok(again.at('spine-01')[0] < again.at('leaf-01')[0]);
    // The first view is that of the switches alone
    assertReadable(again, 9);
    // ... and so does a device that comes with a later scan
    await again.scan(next => { next.nodes.push({ ...device(next, 'leaf-04'), id: 50, name: 'leaf-05' }, { ...device(next, 'gpu-04'), id: 51, name: 'gpu-05' }); });
    assert.deepEqual([again.visible().includes('leaf-05'), again.visible().includes('gpu-05')], [true, false]);
    assert.equal(again.node('leaf-05').style('text-opacity'), '0');

    await again.toggle('toggleEndpoints');
    const third = await open(fabric(), { kept });
    assert.equal(third.visible().length, 10);
    assert.equal(third.get('toggleHostnames').checked, false);
});

test('Problems Only and Force are not kept', async () => {
    const kept = storage();
    const first = await open(withProblems(fabric()), { kept });
    await first.toggle('toggleProblems');
    await first.press('◎ Force');
    const again = await open(withProblems(fabric()), { kept });
    assert.equal(again.get('toggleProblems').checked, false);
    assert.equal(again.visible().length, 10);
    assert.ok(again.button('↓ Vertical').classList.contains('active'));
    assertReadable(again, 9);
});

test('what cannot be read from the browser leaves the page as it starts', async () => {
    const unreadable = [
        storage({ [STORAGE_KEY]: '{not json' }),
        storage({ [STORAGE_KEY]: 'null' }),
        storage({ [STORAGE_KEY]: '{"endpoints":"no","hostnames":0,"ports":"yes","layout":"spiral"}' }),
        { getItem: () => { throw new Error('storage is blocked'); }, setItem: () => { throw new Error('storage is blocked'); } }
    ];
    for (const kept of unreadable) {
        const page = await open(fabric(), { kept });
        assert.deepEqual(['togglePorts', 'toggleHostnames', 'toggleEndpoints'].map(id => page.get(id).checked), [false, true, true]);
        assertReadable(page, 9);
        await page.toggle('toggleEndpoints');
        assert.equal(page.visible().length, 6);
    }
});

test('in select mode a click picks a device instead of opening it', async () => {
    const page = await open(fabric());
    await page.press('⬚ Select');
    await page.tap('leaf-02');
    assert.deepEqual([page.opened.length, page.details(), page.selected(), page.run('location').search], [0, '', ['leaf-02'], '']);
    assert.match(page.get('btn-select').textContent, /\(1\)/);
    await page.key('Escape');
    assert.deepEqual(page.selected(), []);
    await page.tap('leaf-02');
    assert.equal(page.opened.length, 1);
});
