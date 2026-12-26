// The times of a report on the clock of its viewer: html/css/local-time.js
// and the pages that write such a time with a script of their own.
//
// The reports are written by a server that is mostly on UTC. The report
// writers mark each time with its epoch (test_report_time.py).
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

process.env.TZ = 'Europe/Istanbul'; // three hours ahead of the server

const read = name => fs.readFileSync(new URL('../' + name, import.meta.url), 'utf8');
const SCRIPT = read('html/css/local-time.js');
const AT = Date.UTC(2026, 11, 8, 19, 10, 3) / 1000;

// The part of the DOM the script uses. As in a browser, an element of the
// name is set up when it is defined and each time it is put into the page.
function page() {
    const types = new Map();
    class HTMLElement {
        constructor(text, attributes, cell) {
            this.text = text;
            this.attributes = attributes;
            this.parentElement = cell || null;
            this.writes = 0;
        }
        get textContent() { return this.text; }
        set textContent(value) { this.text = value; this.writes += 1; }
        getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
        hasAttribute(name) { return name in this.attributes; }
    }
    const customElements = {
        get: name => types.get(name),
        define(name, type) { assert.ok(!types.has(name), name + ' defined twice'); types.set(name, type); },
    };
    const context = vm.createContext({ window: { customElements }, customElements, HTMLElement });
    const load = () => vm.runInContext(SCRIPT, context);
    load();
    return {
        load,
        put(text, attributes, cell) {
            const element = new (types.get('nfa-time'))(text, attributes, cell);
            element.connectedCallback();
            return element;
        },
    };
}

test('a time is written on the clock of the viewer', () => {
    const { put } = page();
    assert.equal(put('2026-12-08 19:10:03', { at: String(AT) }).textContent, '2026-12-08 22:10:03');
    assert.equal(put('19:10:03', { at: String(AT), short: '' }).textContent, '22:10:03');
    // Three hours before midnight the date is another one.
    assert.equal(put('2026-12-31 21:05:09', { at: String(Date.UTC(2026, 11, 31, 21, 5, 9) / 1000) }).textContent,
        '2027-01-01 00:05:09');
});

test('the text of the server stays when there is nothing to show instead', () => {
    const { put } = page();
    for (const attributes of [{}, { at: '' }, { at: 'x' }, { at: '99999999999999999' }]) {
        assert.equal(put('2026-12-08 19:10:03', attributes).textContent, '2026-12-08 19:10:03');
    }
    // An element the parser has only started: its text is still to come.
    assert.equal(put('', { at: String(AT) }).writes, 0);
});

test('a row that is sorted or filtered is written once', () => {
    const { put } = page();
    const time = put('2026-12-08 19:10:03', { at: String(AT) });
    time.connectedCallback();
    assert.deepEqual([time.textContent, time.writes], ['2026-12-08 22:10:03', 1]);
    // A viewer on the clock of the server: no write at all.
    assert.equal(put('2026-12-08 22:10:03', { at: String(AT) }).writes, 0);
});

test('the filter of the column lists what the cell shows', () => {
    const { put } = page();
    const cells = ['2026-12-08 19:10:03', 'another value'].map(filter => ({ dataset: { filter, sort: String(AT) } }));
    for (const cell of [...cells, { dataset: {} }]) put('2026-12-08 19:10:03', { at: String(AT) }, cell);
    assert.deepEqual(cells.map(cell => cell.dataset), [
        { filter: '2026-12-08 22:10:03', sort: String(AT) }, { filter: 'another value', sort: String(AT) }]);
});

test('loading the script again, or in a browser without custom elements, does no harm', () => {
    page().load();
    vm.runInNewContext(SCRIPT, { window: {} });
});

function slice(source, from, to) {
    const begin = source.indexOf(from), end = source.indexOf(to, begin);
    assert.ok(begin > 0 && end > begin, from);
    return source.slice(begin, end);
}

test('the panels of BGP and PFC/ECN write their times the same way', () => {
    const bgp = vm.runInNewContext(slice(read('nfa/bgp_analyzer.py'),
        'function bgpTime(epoch) {', 'function buildBgpDetailPanel(d) {') + '; bgpTime');
    assert.equal(bgp(AT), '2026-12-08 22:10:03');

    const source = slice(read('nfa/process_pfc_ecn_data.py'), 'function pfcTime(value) {{', 'function pfcSpark(');
    const pfc = vm.runInNewContext(source.replaceAll('{{', '{').replaceAll('}}', '}') + '; pfcTime',
        { pfcEsc: value => 'escaped ' + value });
    assert.equal(pfc('2026-12-08T19:10:03+00:00'), '2026-12-08 22:10:03');
    assert.equal(pfc(''), '—');
    assert.equal(pfc('soon'), 'escaped soon');
});

test('Predictive Analysis shows when its report was written', () => {
    const line = slice(read('html/predictive.html'),
        'var generated = Date.parse(data.generated_at);', 'if (data.truncated) metaEl.textContent');
    const shown = data => vm.runInNewContext(line + '; metaEl.textContent', { metaEl: {}, data });
    assert.equal(shown({ generated_at: '2026-12-08T19:10:03+00:00', elapsed_ms: 12 }),
        'Last Updated: 2026-12-08 22:10:03 (12 ms)');
    assert.equal(shown({}), 'Last Updated: -- (0 ms)');
});

test('LLDP Problems does not repeat its time on the clock of the server', () => {
    const list = { append() {}, appendChild(node) { if (node.tag === 'span') lines.push([node.className, node.textContent]); } };
    const lines = [];
    const show = vm.runInNewContext(slice(read('html/lldp-problem.html'),
        'function displayLLDPResults(', 'window.onload') + '; displayLLDPResults', {
        window: {}, document: { getElementById: () => list, createElement: tag => ({ tag }) } });
    show('Created on 2026-12-08 19-10-03\n\n=== leaf-01 ===\n\nswp1 Fail spine-01 swp1 None None UP\n');
    assert.deepEqual(lines, [['steelBlue', '=== leaf-01 ==='], ['lime', ''],
        ['tomato', 'swp1 Fail spine-01 swp1 None None UP'], ['lime', '']]);
});

test('Timeline shows when the pipeline ran', async () => {
    const source = read('html/timeline.html');
    const shown = async answer => {
        const elements = { lastUpdated: { textContent: '' } };
        await vm.runInNewContext('(async () => {' + slice(source, 'function fmtTime(ts){', 'function severityBadge(')
            + slice(source, "  try {\n    var response = await fetch(noCacheUrl('/monitor-results/.nfa-current.json')",
                "  var banner = document.getElementById('freshnessBanner');") + '})()', {
            allEvents: [1, 2], noCacheUrl: url => url, fetch: async () => answer,
            document: { getElementById: id => elements[id] },
        });
        return elements.lastUpdated.textContent;
    };
    const manifest = value => ({ ok: true, json: async () => value });
    assert.equal(await shown(manifest({ completed_at: '2026-12-08T19:10:03Z' })),
        'Pipeline: 2026-12-08 22:10:03 — 2 event(s) retained');
    for (const answer of [manifest({}), manifest(null), { ok: false }]) {
        assert.equal(await shown(answer), '2 event(s) retained');
    }
});
