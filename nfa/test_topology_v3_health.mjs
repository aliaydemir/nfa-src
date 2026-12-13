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
// Inspect the actual batch uploaded to WebGL without a browser or wall-clock timers.
function packetDrawing() {
    const nodes = [{ name: 'leaf', icon: 'switch' }, ...['gpu-a', 'gpu-b'].map((name) => ({ name, icon: 'server' }))];
    const links = ['swp11', 'swp2', 'swp3'].map((port, k) => ({
        srcDevice: 'leaf', srcIfName: port, tgtDevice: k === 2 ? 'gpu-b' : 'gpu-a',
        tgtIfName: 'eth' + k, is_missing: k === 0 ? 'yes' : 'no',
    }));
    const model = L.buildModel({ nodes, links }), lay = V.layout(model);
    const i = lay.at.get('gpu-a'), j = lay.at.get('gpu-b');
    const S = { model, lay, facets: V.facets(model), colors: new Map(), traffic: new Map(), verified: true, sel: { i, j } };
    const playback = { mode: 'plane', running: true, speed: 1 }, document = { hidden: false };
    const batches = [];
    const gl = { useProgram: noop, uniformMatrix4fv: noop, uniform1f: noop, bindVertexArray: noop, bindBuffer: noop,
        disable: noop, enable: noop, blendFunc: noop, bufferData(_, data) { this.data = data; },
        drawArrays(_, first, count) { batches.push(this.data.slice(first * 9, (first + count) * 9)); } };
    const api = vm.runInNewContext([
        part('const shown =', 'const S ='),
        part('const portIndex =', '// ---------- labels'),
        '({ portIndex, flowCable, makeFlow, drawFlow })',
    ].join('\n'), { L, V, T, S, playback, document, gl, VIEW: { eye: [0, 4, -10], h: 800, dpr: 1 },
        TAN: .35, PF: { u: {} }, vaoF: {}, flowBuf: {} });
    S.ports = api.portIndex(model);
    const flow = api.makeFlow(T.trace(model, lay, i, j, S).result);
    function tick(seconds) {
        batches.length = 0;
        api.drawFlow(flow, seconds);
        return batches;
    }
    return { S, flow, tick, playback, document, api };
}

test('packet enters and leaves through distinct switch LEDs and reaches the target once', () => {
    const { S, flow, tick, api } = packetDrawing();
    assert.equal(api.makeFlow(null), null);
    assert.equal(api.flowCable([{ state: 'missing' }, { state: 'nolldp' }], true), undefined);
    assert.deepEqual([...S.ports.get('leaf').keys()], ['swp2', 'swp3', 'swp11']);
    const [packets] = tick(.26), first = flow.steps[0][0], edge = S.lay.edges[first.id];
    assert.deepEqual([...first.ports], ['eth1', 'swp2']);
    assert.deepEqual([...flow.steps[1][0].ports], ['swp3', 'eth2']);
    const head = packets.slice(-9, -6);
    const expected = V.bezier(edge.p0, edge.c, edge.p1, edge.a === first.from ? .25 : .75);
    assert.ok(expected.every((v, k) => Math.abs(v - head[k]) < 1e-5));
    const [, ingress] = tick(.83), [, egress] = tick(.24);
    assert.equal(ingress.length, 9);
    assert.equal(egress.length, 9);
    assert.notDeepEqual(ingress.slice(0, 3), egress.slice(0, 3));
    const [, arrival] = tick(1.08), dst = S.lay.nodes[S.sel.j];
    assert.deepEqual([...arrival.slice(0, 3)], [dst.x, dst.y, dst.z].map(Math.fround));
    tick(.24);
    assert.deepEqual([flow.cycle, flow.hop], [1, 0]);
});

test('pause and tab visibility freeze flow, speed is continuous, utilization only adds trailing dots', () => {
    const { S, flow, tick, playback, document } = packetDrawing();
    playback.speed = .5;
    tick(.8);
    playback.speed = 2;
    const [base] = tick(.06);
    assert.equal(flow.elapsed, .52);
    playback.running = false;
    assert.deepEqual(tick(2)[0], base);
    playback.running = true;
    document.hidden = true;
    assert.deepEqual(tick(5)[0], base);
    document.hidden = false;
    S.traffic.set(S.lay.edges[flow.steps[0][0].id].key, { pct: 98 });
    const [busy] = tick(0);
    assert.equal(busy.length, base.length + 3 * 9);
    assert.deepEqual(busy.slice(-9), base.slice(-9));
    tick(.5);
    assert.equal(flow.hop, 1);
});

const style = vm.runInNewContext([
    part('const RGB =', 'const num ='),
    part('const traceLabels =', 'const labelBox ='),
    '({ RGB, planeColors, linkColor, traceLabels })',
].join('\n'));

test('plane colour follows the switch at either end without overriding alarms or traffic', () => {
    const { RGB, planeColors, linkColor } = style;
    const colors = planeColors(['EW-P1', 'EW-P2']);
    const p1 = colors.get('EW-P1'), p2 = colors.get('EW-P2');
    const ok = { state: 'ok', problem: false };
    assert.notDeepEqual(p1, p2);
    for (const plane of [p1, p2]) {
        assert.equal(linkColor(plane, undefined, ok, null, false, true), plane);
        assert.equal(linkColor(undefined, plane, ok, null, false, true), plane);
        assert.equal(linkColor(plane, plane, ok, null, false, false), plane);
        for (const state of ['missing', 'nolldp', 'unexpected']) {
            const edge = { state, problem: true };
            assert.equal(linkColor(plane, plane, edge, { pct: 60 }, true, true), RGB[state]);
            assert.equal(linkColor(plane, null, edge, null, false, false), plane);
        }
        assert.equal(linkColor(plane, null, { state: 'nolldp', problem: false }, null, false, true), RGB.nolldp);
        assert.deepEqual([...linkColor(plane, null, ok, null, true, true)], [.35, .39, .45]);
    }
    assert.deepEqual(linkColor(p1, null, ok, { pct: 60 }, true, true), linkColor(p2, null, ok, { pct: 60 }, true, true));
    assert.equal(linkColor(p1, p2, ok, null, false, true), RGB.ok);
    assert.equal(linkColor(undefined, undefined, ok, null, false, true), RGB.ok);
});

test('trace callouts stay on screen and apart when two servers project together or swap order', () => {
    for (const width of [320, 1024, 1600]) {
        for (const x of [1, width / 2, width - 2]) {
            for (const y of [10, 300, 590]) {
                const ends = [
                    { name: 'gpu-srv-01', source: true, p: [x + 1, y] },
                    { name: 'gpu-srv-02', source: false, p: [x, y] },
                ];
                const [a, b] = style.traceLabels(ends, width, 600, y + 50);
                assert.match(a.text, /^DST\s+gpu-srv-02$/);
                assert.match(b.text, /^SRC\s+gpu-srv-01$/);
                assert.ok(a.x >= 0 && b.x + b.w <= width && a.x + a.w < b.x);
                assert.ok(a.y >= 0 && a.y + a.h <= 600);
                if (y === 300) assert.ok(a.y > 350);
            }
        }
    }
});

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

test('traced GPUs stay enlarged on hover and return to normal when the selection is cleared', () => {
    const { S, G, context } = drawing();
    Object.assign(S.lay.nodes[0], { endpoint: true, shared: true });
    Object.assign(S.lay.nodes[1], { endpoint: true, name: 'gpu-srv-02' });
    S.sel = { type: 'path', i: 0, j: 1, trace: { nodes: [0, 1], edges: [0] } };
    S.hover = { type: 'node', i: 0 };
    vm.runInContext('paint()', context);
    assert.deepEqual([...G.nodeState], [5, 5]);
    assert.equal(G.linkState[0], 2);
    S.sel = S.hover = null;
    vm.runInContext('paint()', context);
    assert.deepEqual([...G.nodeState], [0, 0]);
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
