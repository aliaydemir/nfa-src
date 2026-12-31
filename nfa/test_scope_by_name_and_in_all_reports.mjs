// The Analysis Scope could not pick a pod or a row that is to be seen only in the names of
// the switches, and Timeline, Routes, Config-Drift, Fabric-Check and Problems showed the
// whole fabric whatever was chosen. The reports here are built by their analyzers and
// filtered by the real script.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const read = path => fs.readFileSync(new URL('../' + path, import.meta.url), 'utf8');
const settle = () => new Promise(resolve => setTimeout(resolve, 15));
const copy = value => JSON.parse(JSON.stringify(value));

// ── a small DOM ─────────────────────────────────────────────────────────────
const VOID = new Set(['br', 'hr', 'img', 'input', 'link', 'meta', 'path', 'use', 'circle', 'rect']);
const decode = text => text.replace(/&#(\d+);/g, (_, n) => String.fromCharCode(n)).replace(/&(\w+);/g, (all, name) =>
    ({ amp: '&', lt: '<', gt: '>', quot: '"', ne: '≠', mdash: '—', minus: '−', middot: '·', times: '×', nbsp: ' ' })[name] ?? all);
class El {
    constructor(tag, attributes = {}, parent = null) {
        Object.assign(this, { tag, attributes, parent, children: [], style: {}, hidden: 'hidden' in attributes });
        const names = new Set((attributes.class || '').split(/\s+/).filter(Boolean));
        this.classList = { add: (...all) => all.forEach(n => names.add(n)), remove: (...all) => all.forEach(n => names.delete(n)),
            contains: n => names.has(n), toggle: (n, on = !names.has(n)) => { if (on) names.add(n); else names.delete(n); return on; } };
        this.dataset = new Proxy({}, { get: (_, key) => attributes['data-' + String(key).replace(/[A-Z]/g, c => '-' + c.toLowerCase())] });
    }
    get id() { return this.attributes.id || ''; }
    get all() { return this.children.flatMap(child => child instanceof El ? [child, ...child.all] : []); }
    get elements() { return this.children.filter(child => child instanceof El); }
    get textContent() { return this.children.map(child => child instanceof El ? child.textContent : child).join(''); }
    set textContent(value) { this.children = [String(value)]; }
    get cells() { return this.elements.filter(child => ['td', 'th'].includes(child.tag)); }
    get colSpan() { return Number(this.attributes.colspan || 1); }
    get rows() { return this.tag === 'table' ? this.all.filter(e => e.tag === 'tr' && e.closest('table') === this) : this.elements.filter(e => e.tag === 'tr'); }
    get tBodies() { return this.elements.filter(e => e.tag === 'tbody'); }
    get innerText() { return this.textContent; }
    get tHead() { return this.elements.find(e => e.tag === 'thead') || null; }
    getAttribute(name) { return this.attributes[name] ?? null; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    hasAttribute(name) { return name in this.attributes; }
    removeAttribute(name) { delete this.attributes[name]; }
    matches(selector) { return selector.split(',').some(one => this.fits(one.trim().split(/\s+/))); }
    fits(parts) {
        const last = parts.at(-1), before = parts.slice(0, -1);
        const tokens = last.match(/^[a-z]+|[#.][\w-]+|\[[^\]]+\]/g) || [];
        if (tokens.join('') !== last) throw new Error('selector ' + last);
        for (const token of tokens) {
            if (token[0] === '#' && this.id !== token.slice(1)) return false;
            if (token[0] === '.' && !this.classList.contains(token.slice(1))) return false;
            if (token[0] === '[') {
                const [name, value] = token.slice(1, -1).split('=');
                if (!this.hasAttribute(name) || (value && this.getAttribute(name) !== value.replace(/^["']|["']$/g, ''))) return false;
            }
            if (/^[a-z]/.test(token) && this.tag !== token) return false;
        }
        if (!before.length) return true;
        if (before.at(-1) === '>') return !!this.parent && this.parent.fits(before.slice(0, -1));
        for (let up = this.parent; up; up = up.parent) if (up.fits(before)) return true;
        return false;
    }
    querySelectorAll(selector) {
        const own = selector.replace(/^:scope > /, '');
        return own === selector ? this.all.filter(e => e.matches(selector))
            : this.all.filter(e => e.matches(own) && e.closest(this.tag) === this);
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    closest(selector) { for (let e = this; e; e = e.parent) if (e.matches(selector)) return e; return null; }
    append(...added) { this.children.push(...added); }
    insertBefore(added) { this.children.unshift(added); }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(e => e !== this); }
}
El.prototype.appendChild = El.prototype.append;
function parse(html) {
    const root = new El('html');
    let at = root;
    const body = html.slice(html.indexOf('<body')).replace(/<(script|style)\b[\s\S]*?<\/\1>/g, '').replace(/<!--[\s\S]*?-->/g, '');
    for (const [, close, tag, attributes, text] of body.matchAll(/<(\/?)([a-zA-Z][\w-]*)((?:[^>"']|"[^"]*"|'[^']*')*)>|([^<]+)/g)) {
        if (text !== undefined) at.children.push(decode(text));
        else if (close) { for (let e = at; e; e = e.parent) if (e.tag === tag.toLowerCase()) { at = e.parent || root; break; } }
        else {
            const values = {};
            for (const [, name, a, b, c] of attributes.matchAll(/([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g)) values[name] = decode(a ?? b ?? c ?? '');
            const made = new El(tag.toLowerCase(), values, at);
            at.children.push(made);
            if (!VOID.has(made.tag) && !attributes.trim().endsWith('/')) at = made;
        }
    }
    return root;
}

// ── the three reports, as their analyzers write them ────────────────────────
const built = spawnSync('python3', ['-c', `
import json, os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, ${JSON.stringify(new URL('.', import.meta.url).pathname)})
import test_new_analysis_pages as t
now, pages = int(time.time()), {}
with tempfile.TemporaryDirectory() as tmp:
    case = t.RoutesAnalyzerTests()
    def run(when):
        analyzer = t.routes.RoutesAnalyzer(os.path.join(tmp, 'monitor-results'), now=when)
        analyzer.managed_devices = ['Leaf1', 'Leaf2', 'Leaf3']
        analyzer.analyze()
        analyzer.export_html(os.path.join(tmp, 'monitor-results', 'routes-analysis.html'))
        analyzer.save_state()
    for when, count, vrfs in ((now - 600, 100, ('default', 'blue')), (now, 40, ('default',))):
        case._snapshot(tmp, 'Leaf1', count, vrfs=vrfs, epoch=when)
        case._snapshot(tmp, 'Leaf2', 100, vrfs=('default', 'red'), epoch=when)
        run(when)
    pages['routes'] = Path(tmp, 'monitor-results', 'routes-analysis.html').read_text()
with tempfile.TemporaryDirectory() as tmp:
    configs = Path(tmp, 'configs'); configs.mkdir()
    def drift(when):
        analyzer = t.config_drift.ConfigDriftAnalyzer(os.path.join(tmp, 'monitor-results'), configs_dir=str(configs), now=when)
        analyzer.managed_devices = ['Leaf1', 'Leaf2', 'Leaf3']
        analyzer.analyze()
        analyzer.export_html(os.path.join(tmp, 'monitor-results', 'config-drift-analysis.html'))
        analyzer.save_state()
    for when, texts in ((now - 200000, 'aa'), (now - 100000, 'ab'), (now - 60, 'bb'), (now, 'bb')):
        for name, text in zip(('Leaf1', 'Leaf2'), texts):
            (configs / (name + '.txt')).write_text('nv set system message ' + text + '\\n')
        drift(when)
    pages['config-drift'] = Path(tmp, 'monitor-results', 'config-drift-analysis.html').read_text()
with tempfile.TemporaryDirectory() as tmp:
    case = t.FabricCheckAnalyzerTests()
    case._run(tmp, case.SIDECAR, config_lines='nv set interface swp49-50 link mtu 9000\\n')
    pages['fabric-check'] = Path(tmp, 'monitor-results', 'fabric-check-analysis.html').read_text()
with tempfile.TemporaryDirectory() as tmp:
    fine = json.loads(json.dumps(case.SIDECAR))
    for ports in fine['ports'].values():
        for port in ports.values(): port.update(mtu=9216, speed=400000)
    case._run(tmp, fine)
    pages['no-finding'] = Path(tmp, 'monitor-results', 'fabric-check-analysis.html').read_text()
    lacks = {'swp21': {'missing': '102', 'configured': '102', 'running': ''}}
    for age in (660, 60):
        case._run(tmp, {**fine, 'bridge_vlans': {'Leaf1': {'checked': ['swp20', 'swp21'], 'missing': lacks}}}, sidecar_age=age)
    pages['without-vlan'] = Path(tmp, 'monitor-results', 'fabric-check-analysis.html').read_text()
import test_vni_that_reaches_no_other_switch as v
case = v.VniTests('test_a_leaf_without_a_remote_vtep'); case.setUp()
leaves = ['Leaf1', 'Leaf2', 'Leaf3', 'Leaf4']
case.scan({leaf: {100102: 3, 100103: 3} for leaf in leaves})
for again in range(2): case.scan({leaf: {100102: 1, 100103: 1} if leaf < 'Leaf3' else {100102: 0, 100103: 0} for leaf in leaves})
pages['bgp'] = case.page; case.doCleanups()
print('PAGES' + json.dumps(pages))
`], { encoding: 'utf8', maxBuffer: 64 * 1024 * 1024, env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' } });
assert.equal(built.status, 0, built.stderr);
const pages = JSON.parse(built.stdout.slice(built.stdout.indexOf('PAGES') + 5));

const scopeModule = read('html/css/analysis-scope.js');
function tab(names, scope, options = {}) {
    const window = {}, { failed = false } = options;
    const storage = new Map(scope ? [['nfa_analysis_scope', JSON.stringify(scope)]] : []);
    const sessionStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) };
    const fetch = async path => path === '/display-aliases.json' ? { ok: true, json: async () => ({ devices: options.labels || {} }) }
        : path.startsWith('/tracking-api') ? { ok: !(options.now?.failed ?? failed), json: async () => ({ success: !(options.now?.failed ?? failed), devices: names.map(hostname => ({ hostname, role: 'ns_leaf', state: 'commissioning' })) }) }
        : { ok: false };
    vm.runInNewContext(scopeModule, { window, sessionStorage, fetch });
    return { api: window.NFAAnalysisScope, sessionStorage };
}

async function report(name, scope, names) {
    const document = parse(pages[name]);
    const body = document.querySelector('body'), listeners = {};
    Object.assign(document, { head: new El('head'), body, documentElement: document, createElement: tag => new El(tag),
        getElementById: id => document.all.find(e => e.id === id) || null, addEventListener: (type, f) => { listeners[type] = f; }, dispatchEvent() {} });
    const { api, sessionStorage } = tab(names, scope);
    const window = { NFAAnalysisScope: api };
    vm.runInNewContext(read('html/lifecycle-scope.js'), { window, document, console, sessionStorage, setTimeout, clearTimeout, CustomEvent: class {},
        location: { pathname: `/monitor-results/${['no-finding', 'without-vlan'].includes(name) ? 'fabric-check' : name}-analysis.html` }, MutationObserver: class { observe() {} disconnect() {} } });
    await settle();
    const hiddenRow = row => row.classList.contains('nfa-lifecycle-hidden') || row.style.display === 'none' || !!row.closest('.nfa-lifecycle-global-only');
    return {
        document, hidden: hiddenRow,
        cards: Object.fromEntries(document.querySelectorAll('.summary-card').map(card =>
            [card.querySelector('.metric-label').textContent, card.querySelector('.metric').textContent])),
        colours: Object.fromEntries(document.querySelectorAll('.summary-card').map(card =>
            [card.querySelector('.metric-label').textContent, ['critical', 'warning', 'excellent', 'info'].find(c => card.classList.contains('card-' + c))])),
        rows: id => document.querySelectorAll(`#${id} > tbody > tr`).filter(row => row.cells.length > 1 && !hiddenRow(row))
            .map(row => row.cells.map(cell => cell.textContent.trim())),
        // What the page's own export would find while the click is handled.
        exported(id) {
            const button = new El('button', { onclick: 'downloadCSV()' });
            listeners.click({ target: button, preventDefault() { throw new Error('stopped'); }, stopImmediatePropagation() {} });
            return document.querySelectorAll(`#${id} > tbody > tr`).filter(row => row.cells.length > 1 && row.style.display !== 'none').length;
        },
    };
}

test('a part of the name is a filter of its own, and works with the others', () => {
    const { api } = tab([]);
    const device = (hostname, more = {}) => ({ hostname, fabric: 'EW', plane: 'EW-P1', state: 'commissioning', ...more });
    const scope = { name: ' EW-P1-leaf-6 ' };
    assert.equal(api.active(scope), true);
    assert.equal(api.active({ name: '  ' }), false);
    assert.deepEqual(['ew-p1-leaf-6', 'EW-P1-Leaf-61.', 'ew-p1-leaf-06', 'ew-p2-leaf-6'].map(name => api.matches(device(name), scope)), [true, true, false, false]);
    assert.equal(api.matches(device('ew-p1-leaf-6', { state: 'handed_over' }), { ...scope, state: 'commissioning' }), false);
    assert.equal(api.matches(device('ew-p1-leaf-6'), { ...scope, fabric: 'NS' }), false);
    assert.equal(api.label(scope), '“EW-P1-leaf-6”');
    assert.equal(api.label({ fabric: 'EW', plane: 'EW-P1', name: 'leaf-6', state: 'handed_over' }), 'EW-P1 · “leaf-6” · Handed Over');
    assert.deepEqual(copy(api.save({ name: 'leaf-6' })), { fabric: 'all', plane: 'all', state: 'all', name: 'leaf-6' });
    assert.equal(api.read().name, 'leaf-6');
    assert.deepEqual(copy(api.save({ name: '' })), { fabric: 'all', plane: 'all', state: 'all' });
    assert.equal(api.normalize({ name: 'x'.repeat(500) }).name.length, 100);
    assert.equal(api.normalize({ name: 7 }).name, undefined);
});

test('the display name that the tables show is found as well', async () => {
    const names = ['ew-p2-leaf-01', 'ew-p2-leaf-02', 'border-01'], labels = { 'EW-P2-leaf-01': 'POD2-LEAF-A', 'border-01': 'EXIT-1' };
    const chosen = async scope => [...(await tab(names, scope, { labels }).api.selection()).names];
    assert.deepEqual(await chosen({ name: 'pod2' }), ['ew-p2-leaf-01']);
    assert.deepEqual(await chosen({ name: 'exit' }), ['border-01']);
    assert.deepEqual(await chosen({ name: 'p2-leaf' }), ['ew-p2-leaf-01', 'ew-p2-leaf-02']);
    // Without the file the hostnames are left
    const { api } = tab(names, { name: 'p2-leaf' });
    assert.equal((await api.selection()).names.size, 2);
});

test('Routes counts what the switches of the scope have', async () => {
    const all = ['Leaf1', 'Leaf2', 'Leaf3'];
    const whole = await report('routes', null, all);
    // "blue" is gone from Leaf1 and stays in its row until it returns.
    assert.deepEqual(whole.cards, { 'ROUTES (FABRIC-WIDE)': '240', 'VRFS ON SWITCHES, WITH MGMT': '3', 'DEVICES REPORTING': '2/3', 'ROUTE ANOMALIES (24H)': '2', 'BGP ROUTES': '240' });
    const one = await report('routes', { name: 'leaf1' }, all);
    assert.deepEqual(one.cards, { 'ROUTES (IN SCOPE)': '40', 'VRFS ON SWITCHES, WITH MGMT': '2', 'DEVICES REPORTING': '1/1', 'ROUTE ANOMALIES (24H)': '2', 'BGP ROUTES': '40' });
    assert.equal(one.colours['ROUTE ANOMALIES (24H)'], 'critical');
    assert.deepEqual(one.rows('rtt').map(row => row.slice(0, 2)), [['Leaf1', 'default'], ['Leaf1', 'blue']]);
    assert.deepEqual(one.rows('evt').map(row => row[1]), ['Leaf1', 'Leaf1']);
    const two = await report('routes', { name: 'leaf2' }, all);
    assert.equal(two.cards['ROUTES (IN SCOPE)'], '200');
    assert.deepEqual([two.cards['ROUTE ANOMALIES (24H)'], two.colours['ROUTE ANOMALIES (24H)']], ['0', 'excellent']);
    assert.equal(two.exported('rtt'), 2);
    assert.equal(two.exported('evt'), 0);
});

test('Routes counts a loss that is not over also after a day', async () => {
    // Two days ago, says the time of the event; the report counted it, the scope did not and was green
    const kept = pages.routes;
    assert.equal((kept.match(/ data-counted='1'/g) || []).length, 2);
    pages.routes = kept.replace(/(data-counted='1'><td data-sort=')\d+/g, `$1${Math.floor(Date.now() / 1000) - 2 * 86400}`);
    assert.equal((await report('routes', { name: 'leaf1' }, ['Leaf1', 'Leaf2'])).cards['ROUTE ANOMALIES (24H)'], '2');
    pages.routes = kept.replaceAll(" data-counted='1'", '');
    assert.equal((await report('routes', { name: 'leaf1' }, ['Leaf1', 'Leaf2'])).cards['ROUTE ANOMALIES (24H)'], '0');
    pages.routes = kept;
});

test('BGP shows the VNIs that reach no other switch for the switches in the scope', async () => {
    const all = ['Leaf1', 'Leaf2', 'Leaf3', 'Leaf4'];
    const list = async scope => {
        const { document, hidden } = await report('bgp', scope, all);
        const box = document.getElementById('isolated-vnis');
        return { count: document.getElementById('isolated-vnis-count').textContent, box: hidden(box), numbers: hidden(document.querySelector('#evpn .summary-grid')),
            rows: box.querySelectorAll('tr').filter(row => row.cells[0].tag === 'td' && !hidden(row)).map(row => row.cells[0].textContent) };
    };
    assert.deepEqual(await list(null), { count: '4', box: false, numbers: false, rows: ['Leaf3', 'Leaf4'] });
    // What the scope cannot count is hidden, the list is not: also when the scope was that very switch it had gone
    assert.deepEqual(await list({ name: 'leaf3' }), { count: '2', box: false, numbers: true, rows: ['Leaf3'] });
    assert.deepEqual(await list({ name: 'leaf1' }), { count: '0', box: true, numbers: true, rows: [] });
});

test('Config-Drift counts the changes of the switches in the scope', async () => {
    const all = ['Leaf1', 'Leaf2', 'Leaf3'];
    const whole = await report('config-drift', null, all);
    assert.deepEqual(Object.values(whole.cards), ['3', '1', '2', '2', '1']);
    const late = await report('config-drift', { name: 'leaf2' }, all);
    assert.deepEqual(late.cards, { 'DEVICES TRACKED': '1', 'DEVICES CHANGED (24H)': '0', 'DEVICES CHANGED (7D)': '1', 'DRIFT EVENTS (90D)': '1', 'MISSING CONFIGS': '0' });
    assert.equal(late.colours['DEVICES CHANGED (24H)'], 'excellent');
    assert.deepEqual([late.rows('evt').length, late.rows('devt').map(row => row[0])], [1, ['Leaf2']]);
    const missing = await report('config-drift', { name: 'leaf3' }, all);
    assert.deepEqual([missing.cards['MISSING CONFIGS'], missing.colours['MISSING CONFIGS']], ['1', 'warning']);
});

test('Fabric-Check shows a link when one end is in the scope, and no count it cannot make', async () => {
    const all = ['Leaf1', 'Spine1', 'Spine2'];
    const whole = await report('fabric-check', null, all);
    assert.deepEqual([whole.cards['LINKS CHECKED'], whole.cards['MTU MISMATCHES'], whole.cards['SPEED MISMATCHES'], whole.cards['CONFIG ≠ RUNNING MTU']], ['2', '1', '1', '2']);
    assert.equal(whole.rows('mtut').length, 2);
    const one = await report('fabric-check', { name: 'spine1' }, all);
    assert.deepEqual([one.cards['LINKS CHECKED'], one.cards['DEVICES COVERED'], one.cards['MTU MISMATCHES'], one.cards['SPEED MISMATCHES'], one.cards['CONFIG ≠ RUNNING MTU']],
        ['—', '—', '1', '0', '0']);
    assert.equal(one.cards['FEC MISMATCHES'], 'N/A');
    const vlan = await report('without-vlan', { name: 'leaf1' }, all), other = await report('without-vlan', { name: 'spine1' }, all);
    assert.deepEqual([vlan, other].map(page => [page.cards['PORTS WITHOUT THEIR VLAN'], page.rows('fct').length]), [['1', 1], ['0', 0]]);
    // "of 82 bridge ports that are up" is said of the whole fabric
    const notes = page => page.document.querySelectorAll('.summary-card .metric-sub').filter(note => !page.hidden(note)).map(note => note.textContent.trim());
    assert.deepEqual([notes(await report('without-vlan', null, all)).filter(text => /^of \d/.test(text)).length, notes(vlan).filter(text => /^of \d/.test(text)).length], [1, 0]);
    assert.equal(one.rows('fct').length, 1);
    assert.equal(one.rows('mtut').length, 0);
    assert.equal(one.exported('mtut'), 0);
    // What the file holds: no title of a table that is not on the page
    const script = pages['fabric-check'], files = [];
    for (const page of [whole, one]) {
        const link = { click() {}, remove() {} };
        vm.runInNewContext(script.slice(script.indexOf('function csvEsc('), script.indexOf("document.addEventListener('DOMContentLoaded'")) + 'downloadCSV();',
            { document: { getElementById: page.document.getElementById, createElement: () => link, body: { appendChild() {} } }, URL: { createObjectURL: () => '' }, nfaCSV: text => { files.push(text); } });
    }
    assert.match(files[0], /Findings[\s\S]*Fabric MTU Distribution/);
    assert.match(files[1], /Findings/);
    assert.doesNotMatch(files[1], /MTU Distribution|no rows/);
    // Without a finding the row that says so is seen
    const none = await report('no-finding', { name: 'spine1' }, all);
    const [row] = none.document.querySelectorAll('#fct > tbody > tr');
    assert.match(row.textContent, /No link consistency/);
    assert.deepEqual([row.getAttribute('data-lifecycle-scoped-row'), none.hidden(row)], ['0', false]);
});

// ── Timeline and Problems ask for the scope themselves ──────────────────────
async function timeline(scope, options) {
    const source = [...read('html/timeline.html').matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).find(text => text.includes('async function loadEvents'));
    const elements = {}, events = [];
    const one = key => (elements[key] ??= { style: {}, innerHTML: '', textContent: '', tBodies: [{ rows: [] }], tHead: { rows: [{ cells: [] }] },
        classList: { add() {}, remove() {}, toggle() {}, contains() {} }, addEventListener() {}, setAttribute() {}, removeAttribute() {}, getAttribute: () => null,
        querySelectorAll: () => [], querySelector: () => null, closest: () => null });
    const now = Math.floor(Date.now() / 1000);
    const context = vm.createContext({ console, location: { hash: '' }, setInterval() {}, CustomEvent: class { constructor(type) { this.type = type; } },
        document: { getElementById: one, querySelector: one, querySelectorAll: () => [], addEventListener() {}, visibilityState: 'visible',
            documentElement: { dataset: {} }, dispatchEvent: event => events.push(event.type) },
        window: { addEventListener() {}, NFAAnalysisScope: tab(['Leaf-61', 'Leaf-7'], scope, options).api },
        fetch: async url => ({ ok: true, status: 200, json: async () => (url.includes('/events/link-flap') || url.includes('/events/flap')
            ? { events: ['Leaf-61', 'leaf-7', 'gone-6'].map((device, i) => ({ ts: now - i, device, kind: 'link-flap' })) } : { events: [] }) }) });
    vm.runInContext(source, context);
    await settle();
    return { devices: copy(vm.runInContext('allEvents.map(event => event.device)', context)), events, ready: context.document.documentElement.dataset.nfaScopeReady,
        info: one('lastUpdated').textContent, banner: one('freshnessBanner'), table: one('#tlt tbody').innerHTML,
        again: async () => { await context.loadScopedEvents(); return copy(vm.runInContext('allEvents.map(event => event.device)', context)); } };
}

test('Timeline shows the events of the switches in the scope', async () => {
    const whole = await timeline(null);
    assert.deepEqual(whole.devices, ['Leaf-61', 'leaf-7', 'gone-6']);
    assert.deepEqual(whole.events, ['nfa-scope-ready']);
    const one = await timeline({ name: 'LEAF-6' });
    assert.deepEqual([one.devices, one.ready], [['Leaf-61'], '1']);
    assert.match(one.info, /^1 event\(s\) retained · “LEAF-6”$/);
    assert.deepEqual((await timeline({ name: 'leaf-9' })).devices, []);
    const unknown = await timeline({ name: 'leaf-6' }, { failed: true });
    assert.deepEqual([unknown.devices, unknown.events], [[], ['nfa-scope-ready']]);
    assert.equal(unknown.banner.style.display, 'block');
    assert.match(unknown.banner.textContent, /could not be verified, so no events are shown/);
    // One refresh without an answer: the switches that were read before still are the scope.
    const now = { failed: false }, open = await timeline({ name: 'leaf-6' }, { now });
    now.failed = true;
    assert.deepEqual([await open.again(), open.banner.style.display], [['Leaf-61'], 'none']);
});

test('Problems shows the switches of the scope', async () => {
    const page = read('html/lldp-problem.html');
    const code = page.slice(page.indexOf('        let refreshTimer = null;'), page.indexOf('        window.onload = '));
    const text = ['Created on 2026-12-30 17-50-00', '', '===== leaf-61 =====', '-----', 'swp1 Fail a b c d UP', '', '====== leaf-7 ======', '-----', 'swp2 No-Info a b None None UP', ''].join('\n');
    async function show(scope, body = text, options) {
        const area = { lines: [], set innerHTML(value) { this.lines = value ? [value] : []; }, get innerHTML() { return this.lines.join('\n'); },
            set textContent(value) { this.lines = [value]; }, appendChild(e) { if (e.textContent !== undefined) this.lines.push(e.textContent); }, append() {} };
        const label = {}, events = [];
        const context = vm.createContext({ console, REFRESH_INTERVAL_MS: 1, RETRY_DELAY_MS: 1, MAX_RETRIES: 0, STALE_THRESHOLD_MS: 1, setTimeout() {}, clearTimeout() {},
            CustomEvent: class { constructor(type) { this.type = type; } }, window: { NFAAnalysisScope: tab(['Leaf-61', 'leaf-7'], scope, options).api },
            document: { documentElement: { dataset: {} }, dispatchEvent: event => events.push(event.type), createElement: () => ({}),
                getElementById: id => id === 'metinAlani-1' ? area : id === 'scope-label' ? label : { style: {} } },
            fetch: async () => ({ ok: true, headers: { get: () => '' }, text: async () => body }) });
        vm.runInContext(code, context);
        context.fetchAndDisplayLLDPResults();
        await settle();
        return { said: area.innerHTML, label: label.textContent, events,
            again: async () => { context.fetchAndDisplayLLDPResults(); await settle(); return area.innerHTML; } };
    }
    const whole = await show(null);
    assert.match(whole.said, /leaf-61[\s\S]*swp1[\s\S]*leaf-7[\s\S]*swp2/);
    assert.deepEqual([whole.label, whole.events], ['', ['nfa-scope-ready']]);
    const one = await show({ name: 'leaf-7' });
    assert.match(one.said, /leaf-7[\s\S]*swp2/);
    assert.doesNotMatch(one.said, /leaf-61|swp1/);
    assert.equal(one.label, ' · “leaf-7”');
    assert.match((await show({ name: 'leaf-7' }, text.split('====== leaf-7')[0])).said, /No problems detected!/);
    assert.match((await show({ name: 'leaf-7' }, 'Created on 2026-12-30 17-50-00\n\nGood news, there are no problematic ports among the 0 checked...\n')).said, /No ports matched/);
    const unknown = await show({ name: 'leaf-7' }, text, { failed: true });
    assert.match(unknown.said, /could not be verified/);
    assert.deepEqual(unknown.events, ['nfa-scope-ready']);
    const now = { failed: false }, open = await show({ name: 'leaf-7' }, text, { now });
    now.failed = true;
    assert.match(await open.again(), /leaf-7[\s\S]*swp2/);
    // A name that no switch has is not a network without problems
    assert.equal((await show({ name: 'leaf-9' })).said, 'No switches match the selected Analysis Scope.');
});

test('Problems says when its list stands still', async () => {
    const page = read('html/lldp-problem.html');
    const elements = {}, timers = [], report = { ok: true, status: 200 };
    const context = vm.createContext({ console, REFRESH_INTERVAL_MS: 60000, RETRY_DELAY_MS: 5000, MAX_RETRIES: 1, STALE_THRESHOLD_MS: 3600000,
        setTimeout: (_work, delay) => timers.push(delay), clearTimeout() {}, CustomEvent: class {}, window: { NFAAnalysisScope: { selection: async () => ({}) } },
        document: { documentElement: { dataset: {} }, dispatchEvent() {}, createElement: () => ({}),
            getElementById: id => elements[id] ??= { style: {}, textContent: '', appendChild(e) { this.textContent += e.textContent || ''; }, append() {} } },
        fetch: async () => ({ ...report, headers: { get: () => new Date(Date.now() - (report.age || 0)).toUTCString() },
            text: async () => 'Created on 2026-12-30 17-50-00\n\n=== leaf-7 ===\nswp2 No-Info a b None None UP\n' }) });
    vm.runInContext(page.slice(page.indexOf('        let refreshTimer = null;'), page.indexOf('        window.onload = ')), context);
    async function minute(answer) {
        Object.assign(report, { age: 0 }, answer);
        context.fetchAndDisplayLLDPResults();
        await settle();
        const warning = elements['stale-warning'];
        assert.equal(warning.style.display, warning.textContent ? '' : 'none');
        assert.match(elements['metinAlani-1'].textContent, /leaf-7/);
        return [warning.textContent, timers.at(-1)];
    }
    assert.deepEqual(await minute({}), ['', 60000]);
    // Closed exports: the session of the page ended
    assert.deepEqual(await minute({ ok: false, status: 401 }), [' (signed out, no longer updated. Reload the page to sign in)', 60000]);
    assert.deepEqual(await minute({ ok: true, status: 200 }), ['', 60000]);
    assert.deepEqual(await minute({ ok: false, status: 502 }), ['', 5000]);
    assert.deepEqual(await minute({}), [' (no longer updated, the report could not be read)', 60000]);
    assert.deepEqual(await minute({ ok: true, status: 200, age: 7200000 }), [' (stale - report is older than 1 hour)', 60000]);
});

test('the shell gives these reports their scope', () => {
    const index = read('html/index.html');
    const sets = {};
    vm.runInNewContext(index.slice(index.indexOf('const LIFECYCLE_SCOPED_REPORTS'), index.indexOf('// Named-target navigation')).replaceAll('const ', 'sets.'), { sets });
    const own = ['/timeline.html', '/lldp-problem.html'], generated = ['/routes-analysis.html', '/config-drift-analysis.html', '/fabric-check-analysis.html'];
    for (const path of [...own, ...generated]) assert.ok(sets.LIFECYCLE_SCOPED_REPORTS.has(path), path);
    for (const path of own) assert.ok(sets.SELF_SCOPED_REPORTS.has(path), path);
    for (const path of generated) assert.ok(!sets.SELF_SCOPED_REPORTS.has(path), path);
    const menu = [...index.matchAll(/<a href="([^"]+)"[^>]*title="([^"]*)"/g)].filter(m => /Analysis|LLDP|Timeline|BMC|Assets|Transceiver|Predictive/.test(m[2])).map(m => m[1]);
    assert.ok(menu.length > 15);
});
