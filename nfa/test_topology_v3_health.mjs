// Exercise the drawing's event handlers on the same inputs as the v3 review.
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const D = require('../html/topology/v2-details.js');
const M = require('../html/topology/map-tools.js');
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

test('refresh keeps the paused hop on identical directed routes and drops it after a port or path change', () => {
    const { S, api, playback } = packetDrawing();
    const ui = {};
    const { trace, rebuild } = vm.runInNewContext([
        part('const shown =', 'const S ='),
        part('const portIndex =', '// ---------- labels'),
        part('const trace =', '// The tour'),
        part('const rebuild =', 'const load = async'),
        '({ trace, rebuild })',
    ].join('\n'), { S, L, V, T, $: (id) => ui[id] ??= {}, options: (field, _, value) => { field.value = value; },
        lldp: () => S.health !== 'reach', reach: () => S.health !== 'lldp', planeColors: style.planeColors,
        showTip: noop, upload: noop, paint: noop, panel: noop, legend: noop, updatePairs: noop, refit: noop,
        say: noop, tell: noop, tourText: noop, tint: noop, address: noop });
    const nodes = ['gpu-a', 'gpu-b'].map((name) => ({ name, icon: 'server' })), links = [];
    for (const plane of [1, 2]) for (const rail of [1, 2]) {
        const name = 'ew-p' + plane + '-leaf-' + rail;
        nodes.push({ name, icon: 'switch' });
        for (const [gpu, port] of [['gpu-a', 'swp1'], ['gpu-b', 'swp2']]) {
            links.push({ srcDevice: name, tgtDevice: gpu, srcIfName: port, tgtIfName: 'eth' + plane + rail, is_missing: 'no' });
        }
    }
    const later = { ...links[3], srcIfName: 'swp10', tgtIfName: 'eth10' };
    const earlier = { ...links[3], srcIfName: 'swp0', tgtIfName: 'eth0' };
    Object.assign(S, { data: { nodes, links: [...links, later] }, sel: null, prefs: { endpoints: true }, health: 'both', scope: 'planes', rail: '' });
    rebuild(true);
    S.sel = trace(S.lay.at.get('gpu-a'), S.lay.at.get('gpu-b'));
    const draw = () => api.drawFlow(S.sel.flow, .5);
    const at = () => Array.from(S.sel.flow.steps[1], (step) => [S.lay.nodes[step.from].name, ...step.ports]);
    S.sel.flow.elapsed = 4.1;
    playback.running = false;
    draw();
    const expected = [['ew-p1-leaf-2', 'swp2', 'eth12'], ['ew-p2-leaf-2', 'swp2', 'eth22']];
    assert.deepEqual(at(), expected);
    S.health = 'reach';
    const sourceIndex = S.sel.i;
    const extra = { name: 'ew-p1-leaf-0', icon: 'switch' };
    for (const data of [S.data, { ...S.data, timestamp: 'new' },
        { nodes, links: [later, ...links] },
        { nodes, links: [earlier, ...links] },
        { nodes: [extra, ...nodes].reverse(), links: [...links].reverse() }]) {
        S.data = data;
        rebuild(true);
        draw();
        assert.deepEqual([S.sel.flow.elapsed, S.sel.flow.cycle, S.sel.flow.hop], [4.1, 1, 1]);
        assert.deepEqual(at(), expected);
    }
    assert.notEqual(S.sel.i, sourceIndex, 'device indices were remapped');
    S.data = { nodes, links: [...links.map((link, i) => i === 3 ? { ...link, srcPortStatus: 'DOWN' } : link), later] };
    rebuild(true);
    assert.equal(S.sel.flow.elapsed, 0);
    assert.deepEqual([...S.sel.flow.plan.rows[1].find((s) => S.lay.nodes[s.from].name === 'ew-p1-leaf-2').ports], ['swp10', 'eth10']);
    S.sel.flow.elapsed = 4.1;
    S.data = { nodes, links: links.map((link, i) => i === 3 ? { ...link, srcIfName: 'swp99' } : link) };
    rebuild(true);
    assert.equal(S.sel.flow.elapsed, 0);
    S.sel.flow.elapsed = 4.1;
    S.rail = '1';
    rebuild(true);
    assert.equal(S.sel.flow.elapsed, 0);
    assert.equal(S.sel.trace.count, 2);
    S.sel.flow.elapsed = 4.1;
    S.sel = trace(S.sel.j, S.sel.i);
    assert.equal(S.sel.flow.elapsed, 0);
    S.sel.flow.elapsed = 4.1;
    S.data = { nodes, links: links.map((link) => ({ ...link, is_missing: 'yes' })) };
    rebuild(true);
    assert.equal(S.sel.flow, null);
    S.data = { nodes, links };
    rebuild(true);
    assert.equal(S.sel.flow.elapsed, 0);
    S.prefs.endpoints = false;
    rebuild(true);
    assert.equal(S.sel, null);
});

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

function drawing(health = 'both', extra = []) {
    const nodes = [{ name: 'leaf', icon: 'switch', unreachable: true }, { name: 'spine', icon: 'switch' }];
    const links = ['yes', 'no'].map((is_missing, i) => ({
        srcDevice: 'leaf', tgtDevice: 'spine', srcIfName: 'swp' + (i + 1), tgtIfName: 'swp' + (i + 1), is_missing,
    }));
    const model = L.buildModel({ nodes, links: links.concat(extra) });
    const lay = T.view(V.layout(model), V.facets(model), '', '', health !== 'reach');
    const S = { model, lay, health, prefs: { problems: false }, docs: {}, limit: M.LIMIT };
    const G = { nodeState: new Float32Array(2), linkState: new Float32Array(1) };
    const ui = { legend: stub(), status: stub(), fresh: stub(), traffic: stub() };
    const context = vm.createContext({ S, D, M, G, gl: { bindBuffer: noop, bufferSubData: noop },
        nodeStateBuf: {}, linkStateBuf: {}, dirty: false, $: (id) => ui[id], STATES: L.STATES,
        STATE_LABEL: { ok: 'Normal', missing: 'Missing', nolldp: 'No LLDP', unexpected: 'Unexpected' },
        el: (tag, attrs, text) => Object.assign(stub(), { text }), num: String, panel: noop, tourText: noop, address: noop,
        updatePairs: noop, rebuild: noop, newData: noop, askSession: noop, lists: { refresh: noop }, say: noop, AbortController, setTimeout, clearTimeout,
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

test('Rail 7 legend shows 2 switches · 1 link and singular device labels', () => {
    const { S, context, ui } = drawing();
    assert.equal(ui.status.text, '2 switches · 2 links');
    const names = ['ew-p1-sw01.r12.site.test', 'ew-p1-leaf-07.r12.site.test', 'ew-p1-leaf-08.r12.site.test'];
    const nodes = names.map((name, i) => ({ name, icon: 'switch', group: 'EW-P1', layerSortPreference: i ? 2 : 1 }));
    const links = names.slice(1).map((srcDevice, i) => ({
        srcDevice, tgtDevice: names[0], srcIfName: 'swp1', tgtIfName: 'swp' + (i + 1), is_missing: i ? 'no' : 'yes',
    }));
    S.model = L.buildModel({ nodes, links });
    S.lay = T.view(V.layout(S.model), V.facets(S.model), 'planes', '7', true);
    vm.runInContext('legend()', context);
    assert.equal(ui.status.text, '2 switches · 1 link');
    S.lay.nodes[1].endpoint = true;
    vm.runInContext('legend()', context);
    assert.equal(ui.status.text, '1 switch · 1 endpoint · 1 link');
});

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
    context.fetch = async (url) => {
        const headers = { get: (key) => new Date((key === 'Date' || cycle === 2 ? now : prior) * 1000).toUTCString() };
        if (url.startsWith('topology.js')) return { ok: cycle !== 1, status: cycle === 1 ? 502 : 200, headers, text: async () => '{"nodes":[],"links":[]}' };
        const data = url === D.SOURCES.hardware && cycle !== 1 ? { generated_at: prior, rows: [{ device: 'leaf-a', health: 'CRITICAL' }] } :
            url === D.SOURCES.bgp && cycle > 0 ? { generated_at: now, rows: [{ device: 'leaf-b', state: 'Established', health: 'OK' }] } : null;
        return { ok: !!data, status: data ? 200 : 500, json: async () => data };
    };
    for (cycle = 0; cycle <= 2; cycle++) {
        await vm.runInContext('load()', context);
        await vm.runInContext('loadDetails()', context);
        assert.equal(S.stale, cycle === 1);
        // The map has the time of its own file, whatever else was read since.
        assert.equal(S.written, cycle === 2 ? now : prior);
        assert.equal(ui.fresh.text.includes('Refresh failed'), cycle === 1);
        assert.equal(ui.fresh.text.includes('Old data'), cycle !== 2);
        // So has each analysis. One that could not be read says so and keeps what it had.
        assert.equal(S.details.generated.hardware, prior);
        assert.equal(S.details.generated.bgp, cycle ? now : undefined);
        assert.ok(S.details.devices.has('leaf-a'));
        assert.equal(S.docs.hardware.failed, cycle === 1 ? 'HTTP 500' : undefined);
        assert.equal(S.docs.bgp.failed, cycle ? undefined : 'HTTP 500');
    }
});

test('a managed device has labeled icon links, for administrators only, and Console uses the selected host', () => {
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
    assert.equal(links('gpu', '/device.html?device=gpu').children.length, 0);      // a server has none
    assert.equal(links('__nfa_host__', '').children.length, 0);
    // Anybody else would only read "Access denied" on both pages.
    S.signedIn = false;
    assert.equal(links(name, href).children.length, 0);
    S.signedIn = true;
    ctx.NFAAuth.isAdmin = () => false;
    assert.equal(links(name, href).children.length, 0);
});

test('a stale LLDP advertisement cannot light a DOWN port or suppress a healthy parallel cable', () => {
    const { S, api } = packetDrawing();
    const nodes = [{ name: 'a', icon: 'switch' }, { name: 'b', icon: 'switch' }];
    const stale = { srcDevice: 'a', tgtDevice: 'b', srcIfName: 'swp1', tgtIfName: 'swp1',
        srcPortStatus: 'UP', tgtPortStatus: 'DOWN', is_missing: 'no' };
    const good = { ...stale, srcIfName: 'swp2', tgtIfName: 'swp3', tgtPortStatus: 'N/A' };
    for (const links of [[stale], [stale, good]]) {
        S.model = L.buildModel({ nodes, links });
        S.lay = V.layout(S.model);
        for (const verified of [true, false]) {
            S.verified = verified;
            const flow = api.makeFlow(T.trace(S.model, S.lay, S.lay.at.get('a'), S.lay.at.get('b'), S).result);
            if (links.length === 1) assert.equal(flow, null);
            else assert.deepEqual([...flow.plan.rows[0][0].ports], ['swp2', 'swp3']);
        }
    }
});

test('a local LLDP failure highlights the device, honours the health layer and joins other alarms there', () => {
    const local = { srcDevice: 'leaf', tgtDevice: 'leaf', srcIfName: 'swp3', tgtIfName: 'swp4', is_missing: 'fail' };
    const { buttons, G, S, ui } = drawing('both', [local]);
    const button = buttons().get('Unexpected');
    assert.equal(button.children[2].text, '1');
    assert.match(ui.status.text, /3 links/);
    button.click();
    assert.equal(G.nodeState[S.lay.at.get('leaf')], 4);
    assert.notEqual(G.nodeState[S.lay.at.get('spine')], 4);
    assert.notEqual(G.linkState[0], 4);
    const stops = V.stops(S.model, S.lay);
    assert.equal(stops.length, 1);
    assert.deepEqual([stops[0].state, stops[0].unreachable, stops[0].edges.length], ['missing', true, 1]);
    const { S: away } = drawing('reach', [local]);
    assert.equal(V.stops(away.model, away.lay, false).length, 0);
    assert.deepEqual(V.stops(away.model, away.lay).map((s) => s.state), ['missing']);
});

test('self-link alerts disappear with their endpoint or filtered rail', () => {
    const nodes = [{ name: 'gpu', icon: 'server' }, ...['ew-p1-leaf-1', 'ew-p1-leaf-2'].map((name) => ({ name, icon: 'switch' }))];
    const links = nodes.slice(0, 2).map(({ name }) => ({ srcDevice: name, tgtDevice: name,
        srcIfName: 'swp1', tgtIfName: 'swp2', is_missing: 'fail' }));
    const model = L.buildModel({ nodes, links });
    assert.equal(V.stops(model, V.layout(model)).length, 2);
    const lay = V.layout(model, { showEndpoints: false });
    assert.equal(V.stops(model, lay).length, 1);
    const filtered = T.view(lay, V.facets(model), 'planes', '2', true);
    assert.deepEqual(filtered.nodes.map((n) => n.name), ['ew-p1-leaf-2']);
    assert.equal(V.stops(model, filtered).length, 0);
});

test('a missing planned self-link contributes to Missing and never to Unexpected', () => {
    const local = { srcDevice: 'leaf', tgtDevice: 'leaf', srcIfName: 'swp3', tgtIfName: 'swp4', is_missing: 'yes' };
    const { buttons, G, S, ui } = drawing('both', [local]);
    assert.equal(buttons().get('Missing').children[2].text, '2');
    assert.equal(buttons().get('Unexpected').children[2].text, '0');
    assert.match(ui.status.text, /3 links/);
    buttons().get('Unexpected').click();
    assert.notEqual(G.nodeState[S.lay.at.get('leaf')], 4);
    const stops = V.stops(S.model, S.lay);
    assert.deepEqual(stops.map((s) => [s.state, s.selfCount, s.edges.length]), [['missing', 1, 1]]);
    const { S: hidden } = drawing('reach', [local]);
    assert.equal(V.stops(hidden.model, hidden.lay, false).length, 0);
});

test('initial packet cable uses natural port order in either direction and skips conflicted ports', () => {
    const { S, api } = packetDrawing();
    const nodes = ['a', 'b'].map((name) => ({ name, icon: 'switch' }));
    const link = (a, b, extra = {}) => ({ srcDevice: 'a', tgtDevice: 'b', srcIfName: a,
        tgtIfName: b, is_missing: 'no', ...extra });
    const all = [link('swp1', 'swp9', { conflict: true }), link('swp10', 'swp1'),
        link('swp2', 'swp3'), link('swp0', 'swp0', { is_missing: 'no_lldp' })];
    const ports = (from, to) => {
        const path = T.trace(S.model, S.lay, S.lay.at.get(from), S.lay.at.get(to), S).result;
        return path && [...api.makeFlow(path).plan.rows[0][0].ports];
    };
    for (const links of [all, [...all].reverse()]) {
        S.model = L.buildModel({ nodes, links });
        S.lay = V.layout(S.model);
        for (const verified of [true, false]) {
            S.verified = verified;
            assert.deepEqual(ports('a', 'b'), ['swp2', 'swp3']);
            assert.deepEqual(ports('b', 'a'), ['swp3', 'swp2']);
        }
    }
    S.model = L.buildModel({ nodes, links: [all[0], all[3]] });
    S.lay = V.layout(S.model);
    S.verified = true;
    assert.equal(ports('a', 'b'), null);
    S.verified = false;
    assert.deepEqual(ports('a', 'b'), ['swp0', 'swp0']);
});
