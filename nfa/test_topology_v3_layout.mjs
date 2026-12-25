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
    for (const kind of ['small', 'big', 'networks']) {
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
    for (const kind of ['small', 'big', 'networks']) {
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

test('a server plugged into the wrong switch stays under the one it is planned on, in the dome most of its planned cables go to', () => {
    const at = (lay, name) => { const { x, y, z, block, parent } = lay.nodes[lay.at.get(name)]; return { x, y, z, block, parent }; };
    const f = fabric();
    leafSpine(f, 'one', { leaves: 3, hosts: 1 });
    leafSpine(f, 'two', { leaves: 3, hosts: 1 });
    const before = place(f.data()).lay;
    // By name the wrong switch comes first, and most cables go to the wrong network.
    f.link('one-leaf-1', 'one-host-2-1', 'fail');
    for (const leaf of [1, 2, 3]) f.link('one-leaf-' + leaf, 'two-host-3-1', 'fail');
    const { model, lay } = place(f.data());
    assert.equal(Array.from(model.edges.values()).filter((edge) => edge.stray).length, 4);
    assert.equal(lay.edges.filter((edge) => edge.problem).length, 4, 'the wrong cables are drawn all the same');
    for (const name of ['one-host-2-1', 'two-host-3-1']) assert.deepEqual(at(lay, name), at(before, name));
    // Where the plan names no switch for it, the cable that is there says where it stands.
    f.link(f.add('box-1', 3, 'server'), f.add('box-2', 3, 'server'));
    f.link('one-leaf-2', 'box-1', 'fail');
    assert.equal(at(place(f.data()).lay, 'box-1').parent, 'one-leaf-2');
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
    for (const kind of ['small', 'big', 'networks']) {
        const data = V.example(kind), { model } = place(data);
        assert.equal(data.example, true);
        const states = new Set();
        model.edges.forEach((edge) => states.add(edge.state));
        assert.deepEqual(Array.from(states).sort(), ['missing', 'nolldp', 'ok', 'unexpected']);
        assert.ok(data.nodes.every((n) => /^(?:(?:ss|spine|leaf|server|p\d\d-(?:spine|leaf|srv))-[\d-]+|dc1-a-(?:sw|nd)-[a-z]+\d+|wan\d\.example\.net)$/.test(n.name)), 'only made-up names');
    }
});

// ---------- networks that share their servers ----------
const roles = (lay, dome) => Array.from(new Set(lay.nodes.filter((n) => n.block === dome && !n.endpoint).map((n) => n.short.replace(/\d+$/, '')))).sort();
const domeOf = (lay, label) => lay.blocks.findIndex((b) => b.label === label);

test('networks that share no layer are a dome each, with or without the servers that tie them together', () => {
    for (const showEndpoints of [true, false]) {
        const { lay } = place(V.example('networks'), { showEndpoints });
        assert.deepEqual(lay.blocks.map((b) => b.label).sort(), ['EW-P1', 'EW-P2', 'ft', 'mg']);
        assert.deepEqual(roles(lay, domeOf(lay, 'mg')), ['mgb', 'mgc', 'mgl', 'mgs']);
        assert.deepEqual(roles(lay, domeOf(lay, 'ft')), ['ftb', 'ftl', 'fts']);
        for (const plane of ['EW-P1', 'EW-P2']) {
            const mine = lay.nodes.filter((n) => n.block === domeOf(lay, plane) && !n.endpoint);
            assert.deepEqual(roles(lay, domeOf(lay, plane)), ['bkl', 'bks']);
            assert.equal(mine.length, 152);
            // A plane is the switches that are cabled to each other: leaves 1-120 with spines 1-32.
            const low = plane === 'EW-P1';
            assert.ok(mine.every((n) => (Number(n.short.match(/\d+$/)[0]) <= (n.short.startsWith('bkl') ? 120 : 32)) === low), plane);
        }
        // The border switches above both networks go with the layers next to their own.
        assert.equal(lay.nodes[lay.at.get('dc1-a-sw-mgb1')].block, domeOf(lay, 'mg'));
        lay.blocks.forEach((a, i) => lay.blocks.forEach((b, j) => {
            if (i < j) assert.ok(Math.hypot(a.cx - b.cx, a.cz - b.cz) >= a.r + b.r, a.label + ' and ' + b.label + ' overlap');
        }));
        lay.nodes.filter((n) => !n.shared).forEach((n) => { const b = lay.blocks[n.block]; assert.ok(Math.hypot(n.x - b.cx, n.z - b.cz) <= b.r + 1e-9, n.name + ' is outside its dome'); });
    }
});

test('pods that share their layers stay sectors of one dome', () => {
    const { lay } = place(V.example('big'));
    assert.equal(lay.blocks.length, 1);
    assert.equal(lay.blocks[0].pods.length, 16);
    // Two pods numbered apart under one pair of super spines are two domes, the super spines with the nearer one.
    const f = fabric(), top = [f.add('core-1', 1), f.add('core-2', 1)];
    const a = leafSpine(f, 'east', { spines: 2, leaves: 4, layers: [2, 3, 9] }), b = leafSpine(f, 'west', { spines: 2, leaves: 4, layers: [5, 6, 9] });
    a.up.concat(b.up).forEach((spine) => top.forEach((core) => f.link(core, spine)));
    const split = place(f.data()).lay;
    assert.deepEqual(split.blocks.map((block) => block.label).sort(), ['east', 'west']);
    assert.equal(split.nodes[split.at.get('core-1')].block, domeOf(split, 'east'));
    assert.ok(split.edges.filter((e) => e.far).length === 4, 'the links from the cores to the other dome run between domes');
});

test('a wide, thinly cabled network is a tent, not a plate: its few upper switches stand high above the rim', () => {
    const { lay } = place(V.example('networks'), { showEndpoints: false }), dome = domeOf(lay, 'mg'), block = lay.blocks[dome];
    const of = (role) => lay.nodes.filter((n) => n.block === dome && n.short.startsWith(role));
    const far = (n) => Math.hypot(n.x - block.cx, n.z - block.cz);
    const rim = Math.min(...of('mgl').map(far));
    of('mgs').forEach((n) => {
        assert.ok(far(n) < 0.5 * rim, n.name + ' is near the middle (' + far(n).toFixed(1) + ' of ' + rim.toFixed(1) + ')');
        assert.ok(n.y > 0.6 * block.top, n.name + ' is high (' + n.y.toFixed(1) + ' of ' + block.top.toFixed(1) + ')');
    });
    // Every ring is still under and outside the one above it.
    const order = ['mgb', 'mgc', 'mgs', 'mgl'].map((role) => of(role));
    for (let k = 1; k < order.length; k++) {
        assert.ok(Math.max(...order[k].map((n) => n.y)) < Math.min(...order[k - 1].map((n) => n.y)));
        assert.ok(Math.min(...order[k].map(far)) > Math.max(...order[k - 1].map(far)));
    }
    // A layer that fills its ring stands where it stood: the spines of a plane at 0.36 of its rim.
    const plane = domeOf(lay, 'EW-P1'), spines = lay.nodes.filter((n) => n.block === plane && n.short.startsWith('bks') && n.line === 0);
    const leaves = lay.nodes.filter((n) => n.block === plane && n.short.startsWith('bkl') && n.line === 0);
    const ratio = Math.hypot(spines[0].x - lay.blocks[plane].cx, spines[0].z - lay.blocks[plane].cz) / Math.hypot(leaves[0].x - lay.blocks[plane].cx, leaves[0].z - lay.blocks[plane].cz);
    assert.ok(Math.abs(ratio - V.GEO.top) < 1e-9, 'ratio ' + ratio);
});

test('domes that would carry the same name are told apart by what their own switches start with', () => {
    const build = (names) => {
        const f = fabric();
        names.forEach(([spine, leaf], k) => {
            const up = [1, 2].map((i) => f.add(spine + i, 10 * k + 1)), down = [1, 2, 3].map((i) => f.add(leaf + i, 10 * k + 2));
            up.forEach((s) => down.forEach((l) => f.link(s, l)));
        });
        return place(f.data()).lay.blocks.map((b) => b.label).sort();
    };
    assert.deepEqual(build([['site-x-sw-aas', 'site-x-sw-aal'], ['site-x-sw-bbs', 'site-x-sw-bbl']]), ['aa', 'bb']);
    // Nothing of their own to go by: numbered.
    assert.deepEqual(build([['site-x-sw-s', 'site-x-sw-l'], ['site-x-sw-s1', 'site-x-sw-l1']]), ['site-x-sw 1', 'site-x-sw 2']);
    // Names v2 already tells apart are kept as they are.
    assert.deepEqual(build([['dc-spine-', 'dc-leaf-'], ['oob-spine-', 'oob-leaf-']]), ['dc', 'oob']);
});

test('a label leaves out the start nearly every device has, never the word that says what it is', () => {
    const { lay } = place(V.example('networks'));
    assert.equal(lay.nodes[lay.at.get('dc1-a-sw-bkl17')].short, 'bkl17');
    assert.equal(lay.nodes[lay.at.get('dc1-a-nd-gpu400')].short, 'gpu400');
    assert.equal(lay.nodes[lay.at.get('dc1-a-sw-fw1')].short, 'fw1');            // an endpoint named like a switch
    assert.equal(lay.nodes[lay.at.get('wan1.example.net')].short, 'wan1.example.net');
    const small = place(V.example('small')).lay;
    assert.ok(small.nodes.every((n) => n.short === n.name), 'leaf-01 is not cut down to 01');
    const big = place(V.example('big')).lay;
    assert.ok(big.nodes.every((n) => n.short === n.name), 'a pod prefix only some devices have is kept');
});

test('shared compute racks scale to hundreds of servers, while service hosts stay under their switches', () => {
    const { lay } = place(V.example('networks')), gpu = lay.nodes[lay.at.get('dc1-a-nd-gpu1')];
    const bank = lay.nodes.filter((n) => n.shared);
    assert.equal(bank.length, 960);
    const span = (axis) => Math.max(...bank.map((n) => n[axis])) - Math.min(...bank.map((n) => n[axis]));
    const planes = lay.blocks.filter((b) => b.plane);
    assert.ok(span('x') < planes.reduce((total, b) => total + 2 * b.r, 0), 'bank stays within the compute footprint');
    assert.ok(span('y') < Math.max(...planes.map((b) => b.top)), 'many rows stay compact');
    assert.equal(lay.marks.length, 1);
    assert.equal(lay.marks[0].count, 960);
    assert.equal(gpu.parent, '');
    assert.deepEqual(gpu.planes, ['EW-P1', 'EW-P2']);
    assert.ok(lay.nodes[lay.at.get('dc1-a-nd-svc1')].parent);
    const mine = lay.edges.filter((e) => e.a === lay.at.get(gpu.name) || e.b === lay.at.get(gpu.name));
    assert.equal(mine.length, 12);
    assert.equal(mine.filter((e) => e.far).length, 4);   // frontend and management
    assert.ok(mine.every((e) => e.access));
    // Links between two switches of one dome are never `far`.
    assert.ok(lay.edges.filter((e) => !e.access).every((e) => e.far === (lay.nodes[e.a].block !== lay.nodes[e.b].block)));
});

// Two planes share the same layer numbers and all GPU hosts. In-band and
// management run through separate tiers, joined by a pair of borders.
const dualPlaneLab = () => {
    const f = fabric();
    const many = (prefix, n, layer, icon) => Array.from({ length: n }, (_, i) => f.add(prefix + '-' + String(i + 1).padStart(2, '0'), layer, icon));
    const mesh = (a, b) => a.forEach((x) => b.forEach((y) => f.link(x, y)));
    const gpus = many('gpu-srv', 16, 25, 'server');
    for (const plane of ['ew-p1', 'ew-p2']) {
        const leaves = many(plane + '-leaf', 8, 23);
        mesh(many(plane + '-spine', 4, 21), leaves);
        mesh(leaves, gpus);
    }
    const ns = many('ns-leaf', 8, 15), spines = many('ns-spine', 4, 14), top = many('ns-sspine', 3, 13);
    mesh(ns, spines); mesh(spines, top);
    gpus.forEach((gpu, i) => f.link(gpu, ns[Math.floor(i / 4)]));
    mesh(ns.slice(4, 6), many('cpu-srv', 6, 17, 'host'));
    mesh(ns.slice(6), many('storage', 4, 17, 'host'));
    const borders = many('border', 2, 12, 'router'), oob = many('oobm-spine', 2, 2), fw = f.add('external-fw-01', 11, 'firewall');
    mesh(borders, top); mesh(borders, oob);
    f.link(borders[0], borders[1]); f.link(borders[0], borders[1]);
    mesh([fw], borders); f.link(fw, ns[0]);
    mesh(oob, many('oobm-leaf', 8, 1)); mesh(oob, many('oobm-tor', 4, 3));
    return f.data();
};

test('two compute planes keep independent domes and a centered GPU bank even at identical tiers', () => {
    const data = dualPlaneLab(), { model, lay } = place(data);
    const facets = V.facets(model);
    assert.deepEqual(facets.planes, ['EW-P1', 'EW-P2']);
    assert.deepEqual(facets.rails, ['1', '2', '3', '4', '5', '6', '7', '8']);
    assert.equal(facets.planeOf.size, 24);
    assert.equal(facets.railOf.size, 16);
    assert.equal(facets.railOf.get('ew-p2-leaf-08'), '8');
    assert.ok(!facets.railOf.has('ew-p1-spine-01'));
    assert.equal(lay.nodes.length, 82);
    assert.deepEqual(lay.blocks.map((b) => b.label), ['oobm', 'ns', 'EW-P1', 'EW-P2']);
    assert.deepEqual(lay.blocks.map((b) => b.plane).filter(Boolean), facets.planes);
    assert.equal(lay.edges.length, 438);
    assert.equal(lay.edges.reduce((sum, e) => sum + e.cables, 0), 439);
    assert.equal(lay.edges.filter((e) => e.cables === 2).length, 1);
    const bare = place(data, { showEndpoints: false }).lay;
    assert.equal(bare.nodes.length, 55);  // the firewall icon is an endpoint
    assert.equal(bare.edges.reduce((sum, e) => sum + e.cables, 0), 144);
    const reversed = place({ nodes: data.nodes.slice().reverse(), links: data.links.slice().reverse() }).lay;
    assert.equal(bare.marks.length, 0);
    for (const n of bare.nodes) assert.ok(far(n, lay.nodes[lay.at.get(n.name)]) < 1e-9, n.name);
    for (const [name, plane] of facets.planeOf) {
        const n = lay.nodes[lay.at.get(name)];
        assert.equal(lay.blocks[n.block].label, plane);
        assert.equal(model.nodes.get(name).block, '', 'the shared v2 model was not edited');
    }
    lay.nodes.forEach((n) => assert.ok(far(n, reversed.nodes[reversed.at.get(n.name)]) < 1e-9, n.name));
    const shared = lay.nodes.filter((n) => n.shared);
    assert.equal(shared.length, 16);
    assert.ok(shared.every((n) => n.name.startsWith('gpu-srv-') && !n.parent));
    assert.equal(lay.marks.length, 1);
    const [a, b] = facets.planes.map((label) => lay.blocks[domeOf(lay, label)]);
    assert.ok(Math.abs(a.cx - b.cx) > a.r + b.r);
    assert.equal(lay.marks[0].count, 16);
    assert.equal(lay.marks[0].x, (a.cx + b.cx) / 2);
    assert.equal(lay.marks[0].z, (a.cz + b.cz) / 2);
    assert.deepEqual(Array.from(new Set(shared.map((n) => n.line))), [0, 1]);
    assert.ok(shared.every((n) => Math.sin(n.a) < -0.99));
    assert.ok(shared[0].z - shared[8].z > shared[0].dep);
    assert.equal((shared[0].z + shared[8].z) / 2, lay.marks[0].z);
    const bottom = Math.min(...lay.nodes.filter((n) => !n.shared).map((n) => n.y - n.hgt / 2));
    assert.ok(bottom - shared[0].y >= 2 * V.GEO.tierH, 'room below the racks for both planes to fan out');
    assert.ok(shared[0].y < lay.marks[0].y && lay.marks[0].y < bottom);
    for (const line of [0, 1]) {
        const row = shared.filter((n) => n.line === line);
        assert.equal(row.length, 8);
        assert.equal(new Set(row.map((n) => n.y)).size, 1);
        assert.ok(row[0].x - row[7].x >= Math.abs(a.cx - b.cx), 'outer GPUs reach both plane centres');
        assert.ok(Math.abs(row[0].x + row[7].x - a.cx - b.cx) < 1e-9);
    }
    const gpu = lay.at.get('gpu-srv-01'), cables = lay.edges.filter((e) => e.a === gpu || e.b === gpu);
    assert.equal(cables.length, 17);
    assert.equal(cables.filter((e) => e.far).length, 1);
    assert.equal(V.paths(model, lay, lay.at.get('ew-p1-leaf-01'), lay.at.get('ew-p2-leaf-01')), null);
    assert.ok(nearest(lay.nodes).any >= V.GEO.host.dy - 1e-9);
});

test('GPU silhouettes stay separate from the front, from above and at the initial 3D angle', () => {
    const bank = place(dualPlaneLab()).lay.nodes.filter((n) => n.shared);
    // Project the axis-aligned GPUs onto the camera's right and up axes.
    // Checking each pair also covers diagonally adjacent columns in different rows.
    for (const [az, el] of [[-Math.PI / 2, 0], [-1.9, Math.PI / 2], [-1.9, 0.5]]) {
        const right = [Math.sin(az), 0, -Math.cos(az)];
        const up = [-Math.cos(az) * Math.sin(el), Math.cos(el), -Math.sin(az) * Math.sin(el)];
        const separated = (a, b, [x, y, z]) => {
            const distance = Math.abs((a.x - b.x) * x + (a.y - b.y) * y + (a.z - b.z) * z);
            return distance > Math.abs(x) * a.len + Math.abs(y) * a.hgt + Math.abs(z) * a.dep;
        };
        bank.forEach((a, i) => bank.slice(0, i).forEach((b) => {
            assert.ok(separated(a, b, right) || separated(a, b, up), a.name + ' overlaps ' + b.name);
        }));
    }
});

test('configured planes and rail IDs take precedence over names and never relabel ordinary pods', () => {
    const data = dualPlaneLab();
    data.nodes.forEach((n) => {
        if (n.name.startsWith('ew-p1-')) n.group = 'Compute/Plane B';
        if (n.name.startsWith('ew-p2-')) n.group = 'Plane A';
        if (n.name === 'ew-p2-leaf-08') n.group = 'Plane A/Rail 7';
    });
    const { model, lay } = place(data), f = V.facets(model);
    assert.deepEqual(f.planes, ['Compute/Plane B', 'Plane A']);
    assert.equal(f.planeOf.get('ew-p1-leaf-01'), 'Compute/Plane B');
    assert.equal(f.railOf.get('ew-p2-leaf-08'), '7');
    assert.deepEqual(lay.nodes[lay.at.get('gpu-srv-01')].planes, f.planes);
    assert.deepEqual(V.facets(L.buildModel(V.example('big'))).planes, []);
    const vr = L.buildModel({ nodes: ['ew-p0-leaf-su001-r2', 'ew-p0-leaf-su002-r2', 'ew-p7-leaf-su001-r3', 'ew-p0-spine-001'].map((name) => ({ name, icon: 'switch' })) });
    const multi = V.facets(vr);
    assert.deepEqual(multi.planes, ['EW-P0', 'EW-P7']);
    assert.deepEqual(multi.rails, ['2', '3']);
    assert.equal(multi.railOf.size, 3);
});

test('the tour stops at problems, worst first, once per device, and not at endpoints that are merely silent', () => {
    const data = V.example('networks');
    data.nodes.find((n) => n.name === 'dc1-a-sw-mgl23').unreachable = true;
    const { model, lay } = place(data), stops = V.stops(model, lay);
    const name = (stop) => lay.nodes[stop.at].name;
    assert.deepEqual(stops.map((stop) => [stop.type, name(stop), stop.state, stop.edges.length]), [
        ['node', 'dc1-a-sw-mgl23', 'missing', 0],          // could not be reached
        ['node', 'dc1-a-nd-gpu518', 'missing', 12],        // one dark server, not twelve stops
        ['edge', 'dc1-a-sw-bkl41', 'missing', 1],          // the light stands on the lower end
        ['edge', 'dc1-a-sw-ftl10', 'unexpected', 1],
        ['edge', 'dc1-a-sw-mgl72', 'nolldp', 1],           // silence between two switches
    ]);
    assert.equal(stops[0].unreachable, true);
    model.nodes.get('dc1-a-nd-gpu518').unreachable = true;
    const onlyLinks = V.stops(model, lay, false);
    assert.ok(onlyLinks.every((s) => !s.unreachable));
    assert.deepEqual(onlyLinks.map(name), stops.slice(1).map(name));
    assert.ok(V.stops(model, lay).find((s) => name(s) === 'dc1-a-nd-gpu518').unreachable);
    // 32 servers whose management port never speaks LLDP: drawn in their colour, no problem.
    const silent = lay.edges.filter((e) => e.state === 'nolldp' && e.access);
    assert.equal(silent.length, 32);
    assert.ok(silent.every((e) => !e.problem));
    assert.equal(lay.edges.filter((e) => e.problem).length, 15);
    // Without the servers their links are not there to stop at.
    const bare = place(data, { showEndpoints: false });
    assert.deepEqual(V.stops(bare.model, bare.lay).map(name), ['dc1-a-sw-mgl23', 'dc1-a-sw-bkl41', 'dc1-a-sw-ftl10', 'dc1-a-sw-mgl72']);
    assert.deepEqual(V.stops(place({ nodes: [], links: [] }).model, place({ nodes: [], links: [] }).lay), []);
});

test('one surviving parallel cable keeps a hop without hiding the missing cable', () => {
    for (const states of [['no', 'yes'], ['yes', 'no'], ['yes', 'yes'], ['no', 'no']]) {
        const f = fabric(), leaf = f.add('leaf01', 2), spine = f.add('spine01', 1);
        f.link(leaf, spine, states[0]);
        f.link(spine, leaf, states[1]);
        const { model, lay } = place(f.data());
        assert.equal(lay.edges.length, 1);
        assert.equal(lay.edges[0].problem, states.includes('yes'));
        const path = V.paths(model, lay, lay.at.get(leaf), lay.at.get(spine));
        if (states.includes('no')) {
            assert.equal(path?.hops, 1);
            assert.equal(path.count, 1);
            assert.deepEqual(path.edges, [0]);
        } else assert.equal(path, null);
    }
});

test('paths are all shortest ways over links that are not missing, and never run through a server', () => {
    const { model, lay } = place(V.example('networks')), at = (name) => lay.at.get('dc1-a-' + name);
    const names = (list) => list.map((i) => lay.nodes[i].short);
    // Two leaves of one plane: over each of its 32 spines.
    const pair = V.paths(model, lay, at('sw-bkl1'), at('sw-bkl2'));
    assert.deepEqual([pair.hops, pair.count, pair.nodes.size, pair.edges.length], [2, 32, 34, 64]);
    assert.deepEqual(pair.byHop.map((list) => list.length), [1, 32, 1]);
    assert.deepEqual(names(pair.byHop[1]).slice(0, 3), ['bks1', 'bks2', 'bks3']);
    pair.edges.forEach((e) => assert.ok(pair.nodes.has(lay.edges[e].a) && pair.nodes.has(lay.edges[e].b)));
    // A missing link is not used: the leaf that lost its link to spine 18 reaches it over two other switches.
    assert.equal(V.paths(model, lay, at('sw-bkl41'), at('sw-bkl44')).count, 31);
    const around = V.paths(model, lay, at('sw-bkl41'), at('sw-bks18'));
    assert.equal(around.hops, 3);
    assert.ok(around.edges.every((e) => lay.edges[e].state !== 'missing'));
    // The two planes share only servers, and a server is never in between.
    assert.equal(V.paths(model, lay, at('sw-bkl1'), at('sw-bkl121')), null);
    // A server starts and ends a path: over a leaf it shares, or leaf, spine, leaf.
    assert.equal(V.paths(model, lay, at('nd-gpu1'), at('nd-gpu2')).hops, 2);
    const across = V.paths(model, lay, at('nd-gpu1'), at('nd-gpu900'));
    assert.equal(across.hops, 4);
    assert.ok(Array.from(across.nodes).every((i) => i === at('nd-gpu1') || i === at('nd-gpu900') || !lay.nodes[i].endpoint));
    // A firewall does forward, and so may a device of unknown kind: the two borders reach each other
    // over 8 spines, 4 management borders, 2 firewalls and the 2 routers nothing is known about.
    assert.equal(V.paths(model, lay, at('sw-ftb1'), at('sw-ftb2')).count, 16);
    const bare = place(V.example('networks'), { showEndpoints: false });
    assert.equal(V.paths(bare.model, bare.lay, bare.lay.at.get('dc1-a-sw-ftb1'), bare.lay.at.get('dc1-a-sw-ftb2')).count, 12);
    // From the frontend to the management network: over the borders.
    const long = V.paths(model, lay, at('sw-ftl3'), at('sw-mgl100'));
    assert.deepEqual([long.hops, long.count], [6, 256]);
    assert.equal(V.paths(model, lay, at('sw-bkl1'), at('sw-bkl1')), null);
    assert.equal(V.paths(model, lay, -1, 5), null);
});

test('layers keep clear of each other however a fabric is numbered and however wide a layer is', () => {
    // Thirty layers of two switches: more layers than a dome of that width is high.
    const f = fabric();
    let above = [];
    for (let k = 0; k < 30; k++) {
        const level = [f.add('t' + k + '-a', k), f.add('t' + k + '-b', k)];
        level.forEach((name) => above.forEach((up) => f.link(up, name)));
        above = level;
    }
    assert.ok(nearest(place(f.data()).lay.nodes).switches >= 1.25);
    // A wide layer, wrapped into rows, over a layer of two: the two stand under its outer rows, not among them.
    const g = fabric(), few = [g.add('low-1', 2), g.add('low-2', 2)];
    for (let i = 0; i < 150; i++) g.link(g.add('wide-' + i, 1), few[i % 2]);
    const { lay } = place(g.data()), wide = lay.nodes.filter((n) => n.name.startsWith('wide-'));
    assert.ok(new Set(wide.map((n) => n.line)).size > 1, 'the wide layer is wrapped');
    assert.ok(nearest(lay.nodes).switches >= 1.25);
    few.forEach((name) => assert.ok(lay.nodes[lay.at.get(name)].y < Math.min(...wide.map((n) => n.y)) - 1));
    // A server with no cable stands under the rack of the only switch, not in it.
    const h = fabric();
    h.add('sw-1', 1); h.link('sw-1', h.add('srv-a', 2, 'server')); h.add('srv-b', 2, 'server');
    const lone = place(h.data()).lay;
    assert.equal(lone.nodes.length, 3);
    assert.ok(nearest(lone.nodes).any >= V.GEO.host.dy - 1e-9, 'least distance ' + nearest(lone.nodes).any);
});
