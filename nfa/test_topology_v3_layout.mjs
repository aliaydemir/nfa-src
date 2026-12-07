// Topology 3D places the devices and links of Topology v2's model in space.
// These tests lay out made-up fabrics and check that nothing is left out,
// that nothing stands inside something else, and that what v2 finds in the
// cabling (layers, pods, fabrics) is what the drawing shows.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const V = require('../html/topology/v3-layout.js');

const place = (data, opt) => { const model = L.buildModel(data); return { model, lay: V.layout(model, opt) }; };
const far = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
// The least distance between two devices, and between two switches.
const nearest = (nodes) => {
    const cells = new Map(), key = (x, y, z) => x + ',' + y + ',' + z, at = (v) => Math.floor(v / 2);
    nodes.forEach((n) => { const k = key(at(n.x), at(n.y), at(n.z)); if (!cells.has(k)) cells.set(k, []); cells.get(k).push(n); });
    let any = Infinity, switches = Infinity;
    nodes.forEach((n) => {
        for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
            (cells.get(key(at(n.x) + dx, at(n.y) + dy, at(n.z) + dz)) || []).forEach((o) => {
                if (o === n) return;
                any = Math.min(any, far(n, o));
                if (!n.endpoint && !o.endpoint) switches = Math.min(switches, far(n, o));
            });
        }
    });
    return { any, switches };
};
const fabric = () => {
    const nodes = [], links = [];
    return {
        add(name, layer, icon = 'switch') { nodes.push({ name, icon, layerSortPreference: layer }); return name; },
        link(a, b, state = 'no') { links.push({ srcDevice: a, srcIfName: 'p' + links.length, tgtDevice: b, tgtIfName: 'q' + links.length, is_missing: state }); },
        data() { return { nodes, links }; },
    };
};
const leafSpine = (f, name, { spines = 2, leaves = 4, hosts = 0, layers = [1, 2, 3] } = {}) => {
    const up = [], down = [];
    for (let i = 1; i <= spines; i++) up.push(f.add(name + '-spine-' + i, layers[0]));
    for (let j = 1; j <= leaves; j++) {
        const leaf = f.add(name + '-leaf-' + j, layers[1]);
        down.push(leaf);
        up.forEach((spine) => f.link(spine, leaf));
        for (let h = 1; h <= hosts; h++) f.link(leaf, f.add(name + '-host-' + j + '-' + h, layers[2], 'server'));
    }
    return { up, down };
};

test('every device and every link is drawn, however large the fabric', () => {
    for (const kind of ['small', 'big']) {
        const { model, lay } = place(V.example(kind));
        assert.equal(lay.nodes.length, model.nodes.size, kind);
        assert.equal(lay.edges.length, model.edges.size, kind);
        assert.equal(new Set(lay.nodes.map((n) => n.name)).size, lay.nodes.length);
        lay.nodes.forEach((n, i) => assert.equal(lay.at.get(n.name), i));
        assert.ok(lay.nodes.every((n) => [n.x, n.y, n.z, n.a, n.len, n.hgt, n.dep].every(Number.isFinite)));
    }
    const { lay } = place(V.example('big'));
    assert.equal(lay.nodes.filter((n) => !n.endpoint).length, 572);
    assert.equal(lay.nodes.filter((n) => n.endpoint).length, 7936);
});

test('no device stands inside another', () => {
    for (const kind of ['small', 'big']) {
        const { lay } = place(V.example(kind)), gap = nearest(lay.nodes);
        // Two switches are at least a switch and a quarter apart; a rack's rows are a row apart.
        assert.ok(gap.switches >= 1.25, kind + ' switches ' + gap.switches);
        assert.ok(gap.any >= V.GEO.host.dy - 1e-9, kind + ' devices ' + gap.any);
    }
});

test('a lower layer number stands higher, on a narrower ring', () => {
    for (const kind of ['small', 'big']) {
        const { lay } = place(V.example(kind)), tiers = new Map();
        lay.nodes.filter((n) => !n.endpoint).forEach((n) => {
            if (!tiers.has(n.tier)) tiers.set(n.tier, { lo: Infinity, hi: -Infinity, r: Infinity });
            const t = tiers.get(n.tier);
            t.lo = Math.min(t.lo, n.y); t.hi = Math.max(t.hi, n.y); t.r = Math.min(t.r, Math.hypot(n.x, n.z));
        });
        const order = Array.from(tiers.keys()).sort((x, y) => x - y);
        assert.equal(order.length, kind === 'big' ? 3 : 2);
        for (let k = 1; k < order.length; k++) {
            assert.ok(tiers.get(order[k - 1]).lo > tiers.get(order[k]).hi, kind + ' layer ' + k + ' is under the one above');
            assert.ok(tiers.get(order[k - 1]).r < tiers.get(order[k]).r, kind + ' layer ' + k + ' is wider than the one above');
        }
    }
});

test('a ring too long for the window is wrapped into rows, the outer ones lower', () => {
    const { lay } = place(V.example('big'));
    const leaves = lay.nodes.filter((n) => !n.endpoint && n.tier === 2);
    assert.deepEqual(Array.from(new Set(leaves.map((n) => n.line))).sort(), [0, 1, 2, 3]);
    const first = leaves.find((n) => n.line === 0), last = leaves.find((n) => n.line === 3);
    assert.ok(Math.hypot(last.x, last.z) > Math.hypot(first.x, first.z) && last.y < first.y);
    // 496 leaves in one row would be a ring four times as wide.
    assert.ok(lay.blocks[0].r < 40, 'radius ' + lay.blocks[0].r);
    // The small fabric needs no wrapping.
    assert.ok(place(V.example('small')).lay.nodes.every((n) => n.endpoint || n.line === 0));
});

test('a pod keeps to its own sector of every ring', () => {
    const { lay } = place(V.example('big')), pods = lay.blocks[0].pods;
    assert.deepEqual(pods.map((p) => p.label), Array.from({ length: 16 }, (_, i) => 'p' + String(i + 1).padStart(2, '0')));
    pods.forEach((pod, k) => {
        const mine = lay.nodes.filter((n) => !n.endpoint && n.pod === pod.pod);
        assert.equal(mine.length, 35, pod.label);
        mine.forEach((n) => assert.ok(n.a >= pod.from - 1e-9 && n.a <= pod.to + 1e-9, n.name + ' is outside ' + pod.label));
        if (k) assert.ok(pod.from > pods[k - 1].to, pod.label + ' starts after ' + pods[k - 1].label + ' ends');
    });
    assert.ok(pods[15].to <= Math.PI * 2 + 1e-9);
    // The super spines belong to no pod and go all the way round.
    const crown = lay.nodes.filter((n) => !n.endpoint && n.tier === 0);
    assert.equal(crown.length, 12);
    assert.ok(crown.every((n) => n.pod === -1));
});

test('an endpoint hangs in a rack under the switch it is cabled to', () => {
    const { lay } = place(V.example('small'));
    const ends = lay.nodes.filter((n) => n.endpoint);
    assert.equal(ends.length, 384);
    ends.forEach((e) => {
        const p = lay.nodes[lay.at.get(e.parent)];
        assert.equal(e.parent, 'leaf-' + e.name.slice(7, 9));
        assert.ok(e.y < p.y - p.hgt, e.name + ' is under its switch');
        assert.ok(Math.hypot(e.x - p.x, e.z - p.z) <= p.len / 2, e.name + ' is within its switch');
    });
});

test('a server on two switches hangs under the first and is linked to both', () => {
    const f = fabric(), { down } = leafSpine(f, 'a', { spines: 2, leaves: 2 });
    f.add('srv-1', 3, 'server');
    f.link(down[1], 'srv-1'); f.link(down[0], 'srv-1', 'no_lldp');
    const { lay } = place(f.data()), srv = lay.nodes[lay.at.get('srv-1')];
    assert.equal(srv.parent, 'a-leaf-1');
    const mine = lay.edges.filter((e) => e.a === lay.at.get('srv-1') || e.b === lay.at.get('srv-1'));
    assert.equal(mine.length, 2);
    assert.deepEqual(mine.map((e) => e.state).sort(), ['nolldp', 'ok']);
    assert.ok(mine.every((e) => e.access));
});

test('fabrics that share no cable stand apart, the largest in the middle', () => {
    const f = fabric();
    leafSpine(f, 'dc', { spines: 4, leaves: 12, hosts: 2, layers: [1, 2, 3] });
    leafSpine(f, 'oob', { spines: 2, leaves: 6, layers: [11, 12, 13] });
    f.add('lab-sw-1', 21);
    const { lay } = place(f.data());
    assert.equal(lay.blocks.length, 3);
    const main = lay.blocks.findIndex((b) => b.cx === 0 && b.cz === 0);
    assert.ok(lay.nodes.filter((n) => n.block === main).some((n) => n.name === 'dc-spine-1'));
    lay.blocks.forEach((a, i) => lay.blocks.forEach((b, j) => {
        if (i < j) assert.ok(Math.hypot(a.cx - b.cx, a.cz - b.cz) >= a.r + b.r, 'fabrics ' + i + ' and ' + j + ' overlap');
    }));
    lay.nodes.forEach((n) => { const b = lay.blocks[n.block]; assert.ok(Math.hypot(n.x - b.cx, n.z - b.cz) <= b.r, n.name + ' is outside its fabric'); });
    assert.ok(nearest(lay.nodes).switches >= 1.25);
});

test('a link runs from one of its devices to the other and keeps its state', () => {
    const f = fabric(), { up, down } = leafSpine(f, 'a', { spines: 2, leaves: 3, hosts: 1 });
    f.link(up[0], down[0], 'yes');                 // a second cable of a pair, missing
    f.link(down[0], down[1], 'fail');              // inside one layer
    const { model, lay } = place(f.data());
    lay.edges.forEach((e) => {
        const a = lay.nodes[e.a], b = lay.nodes[e.b];
        assert.ok(Math.hypot(e.p0[0] - a.x, e.p0[1] - a.y, e.p0[2] - a.z) <= a.hgt, 'starts at ' + a.name);
        assert.ok(Math.hypot(e.p1[0] - b.x, e.p1[1] - b.y, e.p1[2] - b.z) <= b.hgt, 'ends at ' + b.name);
        assert.deepEqual(V.bezier(e.p0, e.c, e.p1, 0), e.p0);
        assert.deepEqual(V.bezier(e.p0, e.c, e.p1, 1), e.p1);
        assert.equal(e.state, model.edges.get(e.key).state);
        assert.equal(e.cables, model.edges.get(e.key).cables.length);
    });
    const pair = lay.edges.find((e) => lay.nodes[e.a].name === 'a-leaf-1' && lay.nodes[e.b].name === 'a-spine-1');
    assert.equal(pair.cables, 2);
    assert.equal(pair.state, 'missing');
    // Between two layers the curve bows outward, inside one layer it arcs upward.
    const mid = V.bezier(pair.p0, pair.c, pair.p1, 0.5), straight = [0, 1, 2].map((k) => (pair.p0[k] + pair.p1[k]) / 2);
    assert.ok(Math.hypot(mid[0], mid[2]) > Math.hypot(straight[0], straight[2]));
    const peer = lay.edges.find((e) => e.state === 'unexpected');
    assert.ok(V.bezier(peer.p0, peer.c, peer.p1, 0.5)[1] > Math.max(peer.p0[1], peer.p1[1]));
    // To the server under its own switch it is straight.
    const access = lay.edges.find((e) => e.access);
    assert.deepEqual(access.c, [0, 1, 2].map((k) => (access.p0[k] + access.p1[k]) / 2));
});

test('without endpoints only the switches and their links are placed', () => {
    const { lay } = place(V.example('small'), { showEndpoints: false });
    assert.equal(lay.nodes.length, 40);
    assert.ok(lay.nodes.every((n) => !n.endpoint));
    assert.equal(lay.edges.length, 256);
    assert.ok(lay.edges.every((e) => !e.access));
});

test('an empty topology, a single switch and a device with no cable are still drawn', () => {
    const empty = place({ nodes: [], links: [] }).lay;
    assert.equal(empty.nodes.length, 0);
    assert.ok(empty.box.min.concat(empty.box.max).every(Number.isFinite));
    assert.equal(place(undefined).lay.nodes.length, 0);
    const one = place({ nodes: [{ name: 'sw-1', icon: 'switch', layerSortPreference: 1 }], links: [] }).lay;
    assert.deepEqual([one.nodes[0].x, one.nodes[0].y, one.nodes[0].z], [0, 0, 0]);
    const f = fabric();
    leafSpine(f, 'a');
    f.add('lost-server', 3, 'server');
    const { lay } = place(f.data()), lost = lay.nodes[lay.at.get('lost-server')];
    assert.equal(lost.parent, '');
    assert.ok([lost.x, lost.y, lost.z].every(Number.isFinite));
    assert.ok(nearest(lay.nodes).any > 0.1);
});

test('the same topology is placed the same way every time, whatever its order', () => {
    const data = V.example('small'), again = { nodes: data.nodes.slice().reverse(), links: data.links.slice().reverse() };
    const a = place(data).lay, b = place(again).lay;
    a.nodes.forEach((n) => {
        const o = b.nodes[b.at.get(n.name)];
        assert.ok(far(n, o) < 1e-9, n.name);
    });
});

test('the links of a device are listed from the layer above down', () => {
    const { model, lay } = place(V.example('small'));
    const list = V.adjacency(model, new Map(lay.nodes.map((n) => [n.name, -n.y]))).get('leaf-03');
    assert.equal(list.length, 20);
    assert.deepEqual(list.slice(0, 8).map((item) => item.other), Array.from({ length: 8 }, (_, i) => 'spine-0' + (i + 1)));
    assert.deepEqual(list.slice(8, 10).map((item) => item.other), ['server-03-01', 'server-03-02']);
    assert.ok(list.every((item) => item.edge.a === 'leaf-03' || item.edge.b === 'leaf-03'));
});

test('the example fabrics say that they are examples and show every link state', () => {
    for (const kind of ['small', 'big']) {
        const data = V.example(kind), { model } = place(data);
        assert.equal(data.example, true);
        const states = new Set();
        model.edges.forEach((edge) => states.add(edge.state));
        assert.deepEqual(Array.from(states).sort(), ['missing', 'nolldp', 'ok', 'unexpected']);
        assert.ok(data.nodes.every((n) => /^(?:ss|spine|leaf|server|p\d\d-(?:spine|leaf|srv))-[\d-]+$/.test(n.name)), 'only made-up names');
    }
});
