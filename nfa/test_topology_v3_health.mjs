// Exercise the drawing's event handlers on the same inputs as the v3 review.
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const D = require('../html/topology/v2-details.js');
const V = require('../html/topology/v3-layout.js');
const T = require('../html/topology/v3-tools.js');
const page = readFileSync(new URL('../html/topology/v3.html', import.meta.url), 'utf8');
function part(first, last) {
    const start = page.indexOf(first), end = page.indexOf(last, start);
    assert.ok(start >= 0 && end > start);
    return page.slice(start, end);
}
const stub = () => ({
    children: [], appendChild(child) { this.children.push(child); },
    addEventListener(event, callback) { this[event] = callback; },
    set textContent(value) { this.children = []; this.text = value; },
    classList: { toggle() {} },
});
const noop = () => {};
function drawing(health = 'both') {
    const nodes = [{ name: 'leaf', icon: 'switch', unreachable: true }, { name: 'spine', icon: 'switch' }];
    const links = ['yes', 'no'].map((is_missing, i) => ({
        srcDevice: 'leaf', tgtDevice: 'spine', srcIfName: 'swp' + (i + 1), tgtIfName: 'swp' + (i + 1), is_missing,
    }));
    const model = L.buildModel({ nodes, links });
    const lay = T.view(V.layout(model), V.facets(model), '', '', health !== 'reach');
    const S = { model, lay, health, prefs: { problems: false } };
    const G = { nodeState: new Float32Array(2), linkState: new Float32Array(1) };
    const ui = { legend: stub(), status: stub(), fresh: stub(), traffic: stub() };
    const context = vm.createContext({ S, D, G, gl: { bindBuffer: noop, bufferSubData: noop },
        nodeStateBuf: {}, linkStateBuf: {}, dirty: false, $: (id) => ui[id], STATES: L.STATES,
        STATE_LABEL: { ok: 'Normal', missing: 'Missing', nolldp: 'No LLDP', unexpected: 'Unexpected' },
        el: (tag, attrs, text) => Object.assign(stub(), { text }), num: String, panel: noop, tourText: noop,
        updatePairs: noop, rebuild: noop, say: noop, AbortController, setTimeout, clearTimeout,
    });
    vm.runInContext([
        part('const lldp = () =>', 'const stage ='),
        part('const paint = () =>', '// ---------- camera'),
        part('const legend = () =>', '// ---------- data'),
        part('const displayTime =', 'const showTip ='),
        part('const load = async', '// ---------- events'),
        'legend();',
    ].join('\n'), context);
    const buttons = () => new Map(ui.legend.children.map((b) => [b.children[1].text, b]));
    return { S, G, buttons, context, ui };
}

test('T4: each counted cable lights its pair, including a healthy member of a degraded bundle', () => {
    const { buttons, G } = drawing();
    for (const label of ['Normal', 'Missing']) {
        const button = buttons().get(label);
        assert.equal(button.children[2].text, '1');
        button.click();
        assert.equal(G.linkState[0], 4);
    }
});

test('LLDP and reachability each have their own legend, selection and tour', () => {
    const { buttons, S, G } = drawing('reach');
    assert.deepEqual([...buttons().keys()], ['Unreachable']);
    buttons().get('Unreachable').click();
    assert.equal(G.nodeState[S.lay.at.get('leaf')], 4);
    assert.equal(V.stops(S.model, S.lay, true).length, 1);
    const ll = drawing('lldp');
    assert.equal(ll.buttons().has('Unreachable'), false);
    assert.deepEqual(V.stops(ll.S.model, ll.S.lay, false).map((s) => s.type), ['edge']);
});

test('T3: a successful BGP refresh cannot present stale hardware or topology as current', async () => {
    const { context, ui, S } = drawing();
    const now = 1800000000, prior = now - 86400;
    let cycle = 0;
    const requested = new Set();
    context.fetch = async (url) => {
        requested.add(url.split('?')[0]);
        if (url.startsWith('topology.js')) return { ok: cycle !== 1, status: 502,
            headers: { get: () => new Date((cycle === 2 ? now : prior) * 1000).toUTCString() },
            text: async () => '{"nodes":[],"links":[]}' };
        const bgp = { generated_at: now, rows: [{ device: 'leaf-b', state: 'Established', health: 'OK' }] };
        const hardware = { generated_at: prior, rows: [{ device: 'leaf-a', health: 'CRITICAL' }] };
        const data = url === D.SOURCES.hardware && cycle !== 1 ? hardware :
            url === D.SOURCES.bgp && cycle > 0 ? bgp : null;
        return { ok: !!data, json: async () => data };
    };
    for (cycle = 0; cycle <= 2; cycle++) {
        await vm.runInContext('load()', context);
        await vm.runInContext('loadDetails()', context);
        assert.equal(S.stale, cycle === 1);
        assert.equal(S.modified, (cycle === 2 ? now : prior) * 1000);
        assert.equal(ui.fresh.text.includes('Refresh failed'), cycle === 1);
        assert.equal(S.details.devices.has('leaf-a'), false);
    }
    assert.ok(!requested.has(D.SOURCES.hardware) && !requested.has(D.SOURCES.bgp));
});

test('a managed device has labeled icon links, Console is admin only and uses the selected host', () => {
    const name = 'leaf-03.dc1';
    const S = { signedIn: true, managed: new Set([name, '__nfa_host__']) };
    const tag = (kind, attrs) => ({ kind, attrs, ...stub(), setAttribute() {}, append(...items) { this.children.push(...items); } });
    const ctx = vm.createContext({ S, el: tag, document: { createElementNS: (_, kind) => tag(kind) },
        NFAAuth: { isAdmin: () => true } });
    const links = vm.runInContext(part('const deviceLinks =', 'const panel =') + 'deviceLinks', ctx);
    const href = '/device.html?device=' + name;
    const [page, terminal] = links(name, href).children;
    assert.equal(page.attrs.href, href);
    assert.equal(page.children[1], 'Open device page');
    assert.equal(terminal.children[0].kind, 'svg');
    assert.equal(terminal.children[1], 'Console');
    assert.equal(terminal.attrs.href, '/console.html?target=leaf-03.dc1');
    assert.equal(terminal.attrs.target, '_blank');
    assert.equal(terminal.attrs.rel, 'noopener');
    assert.equal(links('gpu', '//example.org').children.length, 0);
    assert.equal(links('__nfa_host__', '').children.length, 0);
    S.signedIn = false;
    assert.equal(links(name, href).children.length, 1);
    S.signedIn = true;
    ctx.NFAAuth.isAdmin = () => false;
    assert.equal(links(name, href).children.length, 1);
});
