// Topology v2: what is lit, what is under the pointer and how the drawing is
// moved (v2-scene.js). The page and these tests run the same module.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const C = require('../html/topology/v2-scene.js');
const T = require('../html/topology/map-tools.js');

const device = (name, layer = 1, icon = 'switch') => ({ name, icon, layerSortPreference: layer });
const link = (a, b, state = 'no', more = {}) => ({ srcDevice: a, tgtDevice: b, srcIfName: 'swp1', tgtIfName: 'swp2',
    srcPortStatus: 'UP', tgtPortStatus: 'UP', srcPortSpeed: '100G', tgtPortSpeed: '100G', is_missing: state, ...more });
// Spines over leaves over servers, every leaf on every spine, a server per leaf.
const fabric = (spines, leaves) => {
    const names = (word, n) => Array.from({ length: n }, (_, i) => word + '-' + String(i + 1).padStart(2, '0'));
    const top = names('spine', spines), mid = names('leaf', leaves);
    return {
        nodes: [...top.map((n) => device(n, 1)), ...mid.map((n) => device(n, 2)), ...mid.map((n) => device('server-' + n, 3, 'server'))],
        links: mid.flatMap((leaf) => [...top.map((spine) => link(spine, leaf)), link(leaf, 'server-' + leaf)]),
    };
};
const drawn = (data) => {
    const model = L.buildModel(data), out = L.layout(model, { showEndpoints: true, viewW: 1400, viewH: 900 });
    model.edges.forEach((edge) => Object.assign(edge, L.edgePath(out.pos, edge.a, edge.b)));
    return { ...model, pos: out.pos, size: out.size, adj: C.graph(model) };
};
const keyOf = (a, b) => (L.natural(a, b) <= 0 ? a + '\u0000' + b : b + '\u0000' + a);

// ---------- names ----------
test('a name is cut in the middle, and two names never end up as the same one', () => {
    assert.equal(C.cut('leaf-01', 21), 'leaf-01');
    assert.equal(C.cut('frontend-storage-leaf-01', 12), 'fronte…af-01');
    const names = ['leaf01.pod1.dc1.example.net', 'leaf01.pod2.dc1.example.net', 'leaf02.pod1.dc1.example.net', 'short'];
    const labels = C.labels(names, () => 21);
    assert.equal(new Set(labels.values()).size, 4);
    assert.equal(labels.get('short'), 'short');
    names.slice(0, 3).forEach((name) => assert.equal(labels.get(name).length, 21, name));
    // What tells them apart is in the middle, where the cut would be.
    assert.ok(labels.get(names[0]).includes('pod1') && labels.get(names[1]).includes('pod2'));
});

// ---------- problems ----------
test('a device carries as many problems as the problem list has rows for it', () => {
    const states = ['no', 'yes', 'fail', 'no_lldp'], data = fabric(4, 8);
    data.links.forEach((l, i) => { l.is_missing = states[i % 4]; });
    // More than one cable between two devices, and cables of a device to itself.
    data.links.push(link('leaf-01', 'spine-01', 'yes', { srcIfName: 'swp9', tgtIfName: 'swp9' }),
        link('leaf-02', 'leaf-02', 'yes'), link('server-leaf-03', 'server-leaf-03', 'no_lldp'), link('leaf-04', 'leaf-04', 'no_lldp'));
    const model = L.buildModel(data), adj = C.graph(model), rows = T.problems(model);
    model.nodes.forEach((node, name) => {
        const listed = rows.filter((row) => row.a.device === name || (row.b && row.b.device === name));
        const found = C.wiring(model.nodes, adj, name);
        assert.equal(found.problems, listed.length, name);
        const worst = listed.map((row) => row.state).sort((x, y) => L.STATE_RANK[y] - L.STATE_RANK[x])[0] || '';
        assert.equal(found.worst, worst, name);
        assert.equal(found.missing, worst === 'missing', name);
    });
    assert.ok(rows.length > 10);
    // The legend counts cables, problems or not.
    const counts = C.counts(model.nodes, adj);
    assert.equal(Object.values(counts).reduce((x, y) => x + y), data.links.length);
});

// One leaf that did not answer, and each of its servers was red: "critical, 1 link with a wiring problem"
test('a cable that nobody could look at is no problem of the server behind it', () => {
    const model = L.buildModel({ nodes: [device('spine'), device('leaf-1', 2), { ...device('leaf-2', 2), unreachable: true }, device('srv', 3, 'server')],
        links: [link('leaf-1', 'srv'), link('leaf-2', 'srv', 'yes', { srcPortStatus: 'N/A', tgtPortStatus: 'N/A' }), link('leaf-2', 'spine', 'yes')] });
    const adj = C.graph(model), of = (name) => { const { problems, missing, unread } = C.wiring(model.nodes, adj, name); return { problems, missing, unread }; };
    assert.deepEqual(of('srv'), { problems: 0, missing: false, unread: 1 });
    // The spine looked at its own port, and the leaf has one cable of each kind
    assert.deepEqual(of('spine'), { problems: 1, missing: true, unread: 0 });
    assert.deepEqual(of('leaf-2'), { problems: 1, missing: true, unread: 1 });
});

test('a link is a problem in the state of its worst cable that is one', () => {
    const state = (links, name = 'leaf') => {
        const model = L.buildModel({ nodes: [device('spine'), device('leaf', 2), device('srv', 3, 'server')], links });
        return C.problemState(model.nodes, model.edges.get(keyOf(name, name === 'leaf' ? 'spine' : 'leaf')));
    };
    assert.equal(state([link('leaf', 'spine')]), '');
    assert.equal(state([link('leaf', 'spine', 'no_lldp')]), 'nolldp');
    assert.equal(state([link('leaf', 'spine', 'no_lldp'), link('leaf', 'spine', 'yes')]), 'missing');
    assert.equal(state([link('leaf', 'srv', 'no_lldp')], 'srv'), '');
    assert.equal(state([link('leaf', 'srv', 'no_lldp'), link('leaf', 'srv', 'fail')], 'srv'), 'unexpected');
});

test('cables on one line are put into words', () => {
    const cables = (...states) => states.map((state) => ({ state }));
    assert.equal(C.cableText(cables('missing')), '1 link · Missing');
    assert.equal(C.cableText(cables('ok', 'ok', 'ok')), '3 links · Normal');
    assert.equal(C.cableText(cables('ok', 'missing')), '2 cables: 1 missing, 1 normal');
    assert.equal(C.cableText(cables('nolldp', 'ok', 'unexpected', 'ok')), '4 cables: 1 unexpected, 1 no LLDP, 2 normal');
});

// ---------- the same map ----------
test('two scans are the same map in whatever order they are written, and any difference counts', () => {
    const data = () => {
        const out = fabric(2, 4);
        out.nodes.forEach((n, i) => { n.primaryIP = '10.0.0.' + i; });
        out.links.push(link('leaf-01', 'spine-01', 'yes', { srcIfName: 'swp7' }), link('leaf-02', 'leaf-02', 'yes'));
        return out;
    };
    const same = (change) => { const other = data(); change(other); return C.sameMap(L.buildModel(data()), L.buildModel(other)); };
    assert.ok(same(() => {}));
    assert.ok(same((d) => { d.links.reverse(); d.nodes.reverse(); }));
    assert.ok(same((d) => { d.links = d.links.map((l) => ({ ...l, srcDevice: l.tgtDevice, srcIfName: l.tgtIfName, tgtDevice: l.srcDevice, tgtIfName: l.srcIfName })); }));
    assert.ok(same((d) => { d.generatedEpoch = 5; d.lldpScanId = 'x'; }));
    for (const [what, change] of Object.entries({
        state: (d) => { d.links[0].is_missing = 'yes'; },
        port: (d) => { d.links[1].srcIfName = 'swp99'; },
        speed: (d) => { d.links[2].tgtPortSpeed = '400G'; },
        'who is there in place of the planned one': (d) => { d.links[d.links.length - 2].srcPortSees = 'lab-sw-3 swp1'; },     // the open list named the one before
        'why the switch shut it': (d) => { d.links[3].tgtPortShut = 'BPDU guard'; },
        'state of a second cable': (d) => { d.links[d.links.length - 2].is_missing = 'no'; },
        'one more cable': (d) => { d.links.push(link('leaf-01', 'spine-01', 'no', { srcIfName: 'swp8' })); },
        'a cable less': (d) => { d.links.shift(); },
        'a cable of a device to itself': (d) => { d.links[d.links.length - 1].is_missing = 'fail'; },
        address: (d) => { d.nodes[0].primaryIP = '10.9.9.9'; },
        'not reached': (d) => { d.nodes[1].unreachable = true; },
        'another name': (d) => { d.nodes.push(device('new')); d.nodes.pop(); d.nodes[2].layerSortPreference = 9; },
        'a new device': (d) => { d.nodes.push(device('new')); },
        rows: (d) => { d.layerSource = 'builtin'; },
    })) assert.ok(!same(change), what);
});

// ---------- what is lit ----------
test('what is lit is what was asked for, and a filter only takes away what is around it', () => {
    const data = fabric(2, 3);
    data.links.find((l) => l.srcDevice === 'spine-01' && l.tgtDevice === 'leaf-01').is_missing = 'yes';
    const scene = drawn(data), seen = (edge) => edge.state !== 'ok';
    const lit = (sel, more = {}) => {
        const out = C.focus({ ...scene, sel, ...more });
        return out && [Array.from(out.nodes).sort(), out.edges.size];
    };
    assert.equal(lit(null), null);
    assert.deepEqual(lit(null, { hover: { type: 'node', name: 'leaf-02' } }), [['leaf-02', 'server-leaf-02', 'spine-01', 'spine-02'], 3]);
    assert.deepEqual(lit({ type: 'node', name: 'leaf-01' }, { seen }), [['leaf-01', 'spine-01'], 1]);
    assert.deepEqual(lit({ type: 'edge', key: keyOf('leaf-02', 'spine-01') }, { seen }), [['leaf-02', 'spine-01'], 1]);
    const trace = C.tracePaths(scene.nodes, scene.adj, 'leaf-02', 'leaf-03');
    assert.deepEqual(lit({ type: 'path', name: 'leaf-02', to: 'leaf-03', trace }, { seen }), [['leaf-02', 'leaf-03', 'spine-01', 'spine-02'], 4]);
    assert.deepEqual(lit({ type: 'path', name: 'leaf-02', to: 'leaf-03', trace: null }), [['leaf-02', 'leaf-03'], 0]);
    assert.deepEqual(lit({ type: 'state', state: 'missing' }), [['leaf-01', 'spine-01'], 1]);
    assert.deepEqual(lit({ type: 'search', names: ['leaf-03', 'gone'] }), [['leaf-03'], 0]);
    assert.equal(lit({ type: 'node', name: 'gone' }), null);
});

// ---------- one path for many links ----------
test('links share a path only where they do not meet, and none is lost', () => {
    const { edges } = drawn(fabric(4, 40)), all = Array.from(edges.values());
    const parts = C.bundles(all, (edge) => (edge.a.startsWith('server') || edge.b.startsWith('server') ? 'access' : 'fabric'));
    const byPath = new Map(all.map((edge) => [edge.d, edge]));
    let found = 0;
    parts.forEach(({ cls, d }) => {
        const inside = d.split(/(?=M)/).map((one) => byPath.get(one)), ends = inside.flatMap((edge) => [edge.a, edge.b]);
        assert.equal(new Set(ends).size, ends.length, 'where two links meet, both are drawn');
        assert.ok(inside.every((edge) => (cls === 'access') === /server/.test(edge.a + edge.b)));
        found += inside.length;
    });
    assert.equal(found, all.length);
    assert.ok(parts.length <= 2 * 44, 'as many paths as the busiest device has links, not one per link');
    assert.equal(C.bundles(all, () => '').length, 0);
});

// ---------- under the pointer ----------
test('the pointer finds the device, else the nearest link, else nothing', () => {
    const data = fabric(3, 9);
    data.links.push(link('leaf-01', 'leaf-09'));            // an arc over one row
    const scene = drawn(data), at = C.lookup(scene.pos, scene.edges.values());
    scene.pos.forEach((p, name) => assert.deepEqual(at(p.x + p.w / 2, p.y - p.h / 2, 4), { type: 'node', name }));
    let hits = 0;
    scene.edges.forEach((edge) => {
        const [x, y] = C.along(C.numbers(edge.d), 0.37), found = at(x, y, 4);
        assert.ok(found, 'a point of a link is on a link');
        // Where links cross, the other one is as near.
        if (found.key === edge.key) hits += 1;
        else assert.ok(C.distance(C.numbers(scene.edges.get(found.key).d), x, y) < 0.6);
    });
    assert.ok(hits > scene.edges.size * 0.9);
    assert.equal(at(-50, -50, 4), null);
    // As far as it reaches, and no further.
    const steep = scene.edges.get(keyOf('leaf-01', 'spine-01')), [x, y] = C.along(C.numbers(steep.d), 0.5);
    const only = (edge) => edge === steep;
    assert.equal(at(x + 40, y, 4, only), null);
    assert.deepEqual(at(x + 40, y, 60, only), { type: 'edge', key: steep.key });
    assert.equal(at(x, y, 4, () => false), null, 'what a filter hides is not found');
});

test('of two links on one line the worse one is found', () => {
    const pos = new Map([['a', { x: 0, y: 0, w: 20, h: 20 }], ['b', { x: 0, y: 200, w: 20, h: 20 }]]);
    const edge = (state) => ({ key: state, a: 'a', b: 'b', state, d: L.edgePath(pos, 'a', 'b').d });
    for (const order of [['ok', 'missing', 'nolldp'], ['missing', 'nolldp', 'ok']]) {
        assert.deepEqual(C.lookup(pos, order.map(edge))(0, 100, 4), { type: 'edge', key: 'missing' });
    }
});

// ---------- marks that travel ----------
test('marks lie on their links, evenly apart, and only as many as can be drawn', () => {
    const { edges } = drawn(fabric(3, 9)), list = Array.from(edges.values()), track = C.tracks(list);
    const view = { x: 30, y: -20, k: 0.5 }, out = new Float32Array(4 * 5000);
    const at = (i) => [(out[i * 4] - view.x) / view.k, (out[i * 4 + 1] - view.y) / view.k];
    const far = (point) => Math.min(...list.map((edge) => C.distance(C.numbers(edge.d), ...point)));
    const count = C.marks(track, { gap: 40, size: 4, offset: 10 }, view, 1e5, 1e5, out);
    assert.ok(Math.abs(count - track.total / 40) <= track.count, 'one every 40');
    for (let i = 0; i < count; i += 7) assert.ok(far(at(i)) < 0.8, 'on a link');
    // A gap later the same picture: that is what makes it flow without a jump.
    const first = Array.from(out.slice(0, count * 4));
    assert.equal(C.marks(track, { gap: 40, size: 4, offset: 50 }, view, 1e5, 1e5, out), count);
    assert.deepEqual(Array.from(out.slice(0, count * 4)), first);
    assert.equal(C.marks(track, { gap: 40, size: 4, offset: 10 }, { x: -1e6, y: 0, k: 1 }, 800, 600, out), 0, 'none outside the window');
    assert.equal(C.marks(track, { gap: 1, size: 1, offset: 0 }, view, 1e5, 1e5, new Float32Array(40)), 10, 'never more than there is room for');
    // Without a gap: a dot per link that goes from its one end to the other.
    assert.equal(C.marks(track, { part: 0.25 }, view, 1e5, 1e5, out), track.count);
    assert.ok(far(at(3)) < 0.8);
    // The gap grows with the drawing, in steps of the smallest one.
    assert.equal(C.spacing(track, 12, 10, 1e6), 12);
    assert.equal(C.spacing(track, 12, 30, 1e6), 36);
    const wide = C.spacing(track, 12, 10, track.count + 50);
    assert.ok(wide % 12 === 0 && track.total / wide <= 50);
});

// ---------- moving the drawing ----------
test('zooming keeps the place under the pointer and stops at both ends', () => {
    const view = { x: 40, y: -30, k: 0.8 }, place = (v) => [(300 - v.x) / v.k, (200 - v.y) / v.k].map((n) => n.toFixed(6));
    for (const factor of [0.5, 1.3, 1e6, 1e-6]) {
        const to = C.zoom(view, 300, 200, factor);
        assert.deepEqual(place(to), place(view));
        assert.ok(to.k >= C.ZOOM.min && to.k <= C.ZOOM.max);
    }
});

test('what is picked comes into the part of the window that is free, by the shortest way', () => {
    const area = { x: 0, y: 40, w: 600, h: 400 }, view = { x: 10, y: 0, k: 2 };
    const seen = (v, box) => [box.x * v.k + v.x, box.y * v.k + v.y, (box.x + box.w) * v.k + v.x, (box.y + box.h) * v.k + v.y];
    const inside = { x: 100, y: 100, w: 40, h: 20 };
    assert.deepEqual(C.reveal(view, inside, area, 14), view, 'nothing moves for what can be seen');
    const right = C.reveal(view, { ...inside, x: 400 }, area, 14);
    assert.deepEqual([right.y, right.k, seen(right, { ...inside, x: 400 })[2]], [0, 2, 600 - 14]);
    const above = C.reveal(view, { ...inside, y: 0 }, area, 14);
    assert.deepEqual([above.x, seen(above, { ...inside, y: 0 })[1]], [10, 40 + 14]);
    // Larger than that part: its middle.
    const long = { x: 0, y: 100, w: 1000, h: 20 }, [l, , r] = seen(C.reveal(view, long, area, 14), long);
    assert.equal((l + r) / 2, 300);

    // From a list: into the middle, at a size that can be read.
    const small = C.frame({ x: 0, y: 0, k: 0.1 }, inside, area, 28), [x1, y1, x2, y2] = seen(small, inside);
    assert.deepEqual([(x1 + x2) / 2, (y1 + y2) / 2], [300, 240]);
    assert.ok(small.k >= 0.75);
    assert.equal(C.frame({ x: 0, y: 0, k: 1.4 }, inside, area, 28).k, 1.4, 'a size someone chose is kept');
    const all = C.frame({ x: 0, y: 0, k: 2 }, { x: 0, y: 0, w: 5000, h: 100 }, area, 28);
    assert.equal(5000 * all.k, 600 - 56, 'or as large as it fits');
});

test('a hand: what is a click, a pan, a pinch and nothing at all', () => {
    let hand = C.hand();
    hand.down(1, 100, 100, 4);
    assert.equal(hand.move(1, 102, 102), null);
    assert.deepEqual(hand.up(1), { type: 'click', x: 100, y: 100 });
    hand.down(1, 100, 100, 4);
    assert.deepEqual(hand.move(1, 110, 100), { type: 'pan', dx: 10, dy: 0 });
    assert.deepEqual(hand.move(1, 111, 100), { type: 'pan', dx: 1, dy: 0 });
    assert.ok(hand.moving);
    assert.equal(hand.up(1), null);
    assert.ok(!hand.holds && !hand.moving);
    // Nobody pressed: a pointer that only passes.
    assert.equal(hand.move(1, 5, 5), null);
    assert.equal(hand.up(1), null);

    hand = C.hand();
    hand.down(1, 0, 0, 10);
    hand.down(2, 100, 0, 10);
    const wide = hand.move(2, 200, 0);
    assert.deepEqual([wide.type, wide.dx, wide.x, wide.factor], ['pinch', 50, 100, 2]);
    // A third finger does not count, and two on one place do not divide by nothing.
    hand.down(3, 50, 50, 10);
    assert.equal(hand.move(3, 90, 90), null);
    assert.ok(Number.isFinite(hand.move(2, 0, 0).factor));
    assert.ok(Number.isFinite(hand.move(2, 60, 0).factor));
    [3, 2, 1].forEach((id) => assert.equal(hand.up(id), null, 'two fingers are never a click'));
    // Taken away by the browser.
    hand.down(1, 0, 0, 4);
    hand.drop(1);
    assert.equal(hand.up(1), null);
    hand.down(1, 0, 0, 4);
    assert.ok(hand.up(1), 'the next press is a new one');
});
