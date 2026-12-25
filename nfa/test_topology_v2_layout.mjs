// Topology v2 groups devices by their links, not by their names. These tests
// lay out made-up fabrics with very different naming and check that the same
// structure comes out, that nothing overlaps and that the result is stable.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');

// ---------- fabric builders ----------
const fabric = () => {
    const nodes = [], links = [];
    return {
        nodes, links,
        add(name, layer, icon = 'switch', group) {
            nodes.push(Object.assign({ name, icon, layerSortPreference: layer }, group ? { group } : {}));
            return name;
        },
        link(a, b, state = 'no') {
            links.push({ srcDevice: a, srcIfName: 'p' + links.length, tgtDevice: b, tgtIfName: 'q' + links.length,
                         is_missing: state });
        },
        data() { return { nodes, links }; },
    };
};
// Spines over leaves, every leaf to every spine; optional servers under each leaf.
const leafSpine = (f, name, { spines = 4, leaves = 8, hosts = 0, layers = [1, 2, 3] } = {}) => {
    const sp = [], lf = [];
    for (let i = 1; i <= spines; i++) sp.push(f.add(name('spine', i), layers[0]));
    for (let i = 1; i <= leaves; i++) {
        const leaf = f.add(name('leaf', i), layers[1]);
        lf.push(leaf);
        sp.forEach(spine => f.link(leaf, spine));
        for (let h = 1; h <= hosts; h++) f.link(f.add(name('host', (i - 1) * hosts + h), layers[2], 'server'), leaf);
    }
    return { sp, lf };
};
// Super-spines over pods of spines and leaves.
const threeTier = (f, name, { pods = 3, layers = [1, 2, 3, 4], hosts = 0 } = {}) => {
    const top = [];
    for (let i = 1; i <= 4; i++) top.push(f.add(name('super', 0, i), layers[0]));
    for (let p = 1; p <= pods; p++) {
        const sp = [];
        for (let i = 1; i <= 4; i++) {
            const spine = f.add(name('spine', p, i), layers[1]);
            sp.push(spine);
            top.forEach(s => f.link(spine, s));
        }
        for (let i = 1; i <= 6; i++) {
            const leaf = f.add(name('leaf', p, i), layers[2]);
            sp.forEach(spine => f.link(leaf, spine));
            for (let h = 1; h <= hosts; h++) f.link(f.add(name('host', p, i * 10 + h), layers[3], 'server'), leaf);
        }
    }
};
// Names with no pattern at all: the same device always gets the same name.
const opaque = () => {
    const seen = new Map();
    let state = 7;
    return (...key) => {
        const id = key.join('/');
        if (!seen.has(id)) {
            state = (state * 1103515245 + 12345) % 2147483648;
            seen.set(id, 'n' + state.toString(36) + seen.size.toString(36));
        }
        return seen.get(id);
    };
};

// ---------- helpers ----------
const lay = (data, opt) => {
    const model = L.buildModel(data);
    return { model, out: L.layout(model, Object.assign({ viewW: 1500, viewH: 800 }, opt)) };
};
const shape = out => out.blocks.map(block => ({
    nodes: block.nodes.length, pods: block.pods.map(pod => pod.nodes.length).sort((a, b) => a - b),
}));
const assertSound = (data, out, shown) => {
    assert.equal(out.pos.size, shown, 'every shown device is placed once');
    const boxes = Array.from(out.pos.values());
    boxes.forEach(p => {
        assert.ok(p.x - p.w / 2 >= 0 && p.x + p.w / 2 <= out.size.w + 0.01, 'inside the drawing, x');
        assert.ok(p.y - p.h / 2 >= 0 && p.y + p.h / 2 <= out.size.h + 0.01, 'inside the drawing, y');
    });
    const sorted = boxes.slice().sort((a, b) => a.y - b.y || a.x - b.x);
    for (let i = 1; i < sorted.length; i++) {
        const a = sorted[i - 1], b = sorted[i];
        if (Math.abs(a.y - b.y) < a.h) assert.ok(b.x - b.w / 2 >= a.x + a.w / 2 - 0.01, 'devices of a row do not overlap');
    }
    const blocks = out.frames.filter(f => f.kind === 'block');
    blocks.forEach((a, i) => blocks.slice(i + 1).forEach(b => assert.ok(
        a.x + a.w <= b.x + 0.01 || b.x + b.w <= a.x + 0.01 || a.y + a.h <= b.y + 0.01 || b.y + b.h <= a.y + 0.01,
        'fabric frames do not overlap')));
};
const rowOf = (out, name) => out.pos.get(name).y;

// ---------- structure ----------
test('a three-tier fabric gets the same pods whatever its devices are called', () => {
    const namings = {
        dashed: (role, pod, i) => (role === 'super' ? `sspine-${i}` : `pod${pod}-${role}-${String(i).padStart(2, '0')}`),
        terse: (role, pod, i) => (role === 'super' ? `ss${i}` : `p${pod}${role[0]}${i}`),
        upper: (role, pod, i) => `DC1${role.toUpperCase()}${pod * 100 + i}`,
        opaque: opaque(),
    };
    Object.entries(namings).forEach(([label, name]) => {
        const f = fabric();
        threeTier(f, name, { hosts: 2 });
        const { out } = lay(f.data());
        assert.deepEqual(shape(out), [{ nodes: 4 + 3 * (4 + 6 + 12), pods: [22, 22, 22] }], label);
        assertSound(f.data(), out, f.nodes.length);
        // Super-spines above every pod, servers below their leaves.
        const tops = f.nodes.filter(n => n.layerSortPreference === 1).map(n => rowOf(out, n.name));
        const rest = f.nodes.filter(n => n.layerSortPreference > 1).map(n => rowOf(out, n.name));
        assert.ok(Math.max(...tops) < Math.min(...rest), label + ': shared layer on top');
    });
});

test('two layers of one fabric are not split into pods', () => {
    [(role, i) => `${role}${String(i).padStart(2, '0')}`, (role, i) => `site-a-${role}-${i}`, opaque()].forEach(name => {
        const f = fabric();
        const { lf } = leafSpine(f, name, { hosts: 2 });
        for (let i = 0; i < lf.length; i += 2) f.link(lf[i], lf[i + 1]);      // MLAG peer links
        const { out } = lay(f.data());
        assert.deepEqual(shape(out), [{ nodes: 4 + 8 + 16, pods: [] }]);
        assertSound(f.data(), out, f.nodes.length);
    });
});

test('fabrics with the same layer numbers are told apart by their links', () => {
    const build = shared => {
        const f = fabric();
        const fe = leafSpine(f, (role, i) => `fe-${role}${i}`, { spines: 2, leaves: 6 });
        const be = leafSpine(f, (role, i) => `be-${role}${i}`, { spines: 2, leaves: 6 });
        for (let i = 0; shared && i < 6; i++) {
            const host = f.add(`node${i + 1}`, 3, 'server');
            f.link(host, fe.lf[i]);
            f.link(host, be.lf[i]);
        }
        return f;
    };
    // Nothing connects them: two fabrics.
    assert.deepEqual(shape(lay(build(false).data()).out), [{ nodes: 8, pods: [] }, { nodes: 8, pods: [] }]);
    // Servers cabled to both: one fabric, two pods, the servers shared below them.
    const f = build(true), { out } = lay(f.data());
    assert.deepEqual(shape(out), [{ nodes: 22, pods: [8, 8] }]);
    assert.deepEqual(out.blocks[0].pods.map(pod => pod.label).sort(), ['be', 'fe']);
    assert.ok(rowOf(out, 'node1') > rowOf(out, 'fe-leaf1'));
    assertSound(f.data(), out, f.nodes.length);
});

test('layer numbers far apart make separate fabrics; even steps do not', () => {
    const f = fabric();
    leafSpine(f, (role, i) => `oob-${role}${i}`, { spines: 2, leaves: 4, layers: [1, 2, 3] });
    const core = leafSpine(f, (role, i) => `core-${role}${i}`, { spines: 2, leaves: 4, layers: [11, 12, 13] });
    f.link('oob-spine1', core.sp[0]);                       // one uplink joins them
    assert.equal(lay(f.data()).out.blocks.length, 2);

    const spaced = fabric();
    leafSpine(spaced, (role, i) => `${role}${i}`, { hosts: 1, layers: [10, 20, 30] });
    assert.equal(lay(spaced.data()).out.blocks.length, 1);
});

test('an explicit group overrides what the links say', () => {
    const f = fabric();
    const hall = n => (n <= 3 ? 'A' : 'B');
    for (let i = 1; i <= 2; i++) f.add(`core${i}`, 1, 'switch', 'Campus');
    for (let i = 1; i <= 6; i++) {
        f.add(`tor${i}`, 2, 'switch', `Campus/Hall ${hall(i)}`);
        f.link(`tor${i}`, 'core1');
        f.link(`tor${i}`, 'core2');
    }
    f.add('lab-sw1', 2, 'switch', 'Lab');
    f.link('lab-sw1', 'core1');
    const { out } = lay(f.data());
    assert.deepEqual(out.blocks.map(block => block.label).sort(), ['Campus', 'Lab']);
    const campus = out.blocks.find(block => block.label === 'Campus');
    assert.deepEqual(campus.pods.map(pod => [pod.label, pod.nodes]),
        [['Hall A', ['tor1', 'tor2', 'tor3']], ['Hall B', ['tor4', 'tor5', 'tor6']]]);
    assert.deepEqual(out.frames.filter(frame => frame.kind === 'pod').map(frame => frame.label), ['Hall A', 'Hall B']);
    assertSound(f.data(), out, f.nodes.length);
});

test('devices on one layer are still drawn in rows that follow the cabling', () => {
    const f = fabric();
    leafSpine(f, (role, i) => `${role}${i}`, { hosts: 2, layers: [9, 9, 9] });
    f.nodes.forEach(node => { node.icon = 'server'; });        // an unmatched config: everything is a server
    const { out } = lay(f.data());
    const rows = role => new Set(f.nodes.filter(n => n.name.startsWith(role)).map(n => rowOf(out, n.name)));
    assert.equal(rows('spine').size, 1);
    assert.ok(Math.max(...rows('spine')) < Math.min(...rows('leaf')));
    assert.ok(Math.max(...rows('leaf')) < Math.min(...rows('host')));
    assertSound(f.data(), out, f.nodes.length);
});

// ---------- geometry ----------
test('servers are placed under the leaves they are cabled to', () => {
    const f = fabric();
    leafSpine(f, (role, i) => `${role}${i}`, { leaves: 6, hosts: 0 });
    // Added in an order unrelated to the leaves, with names that sort differently.
    [['zeta', 1], ['alpha', 6], ['mid', 3], ['beta', 5], ['omega', 2], ['kappa', 4]].forEach(([name, leaf]) => {
        f.link(f.add(name, 3, 'server'), `leaf${leaf}`);
    });
    const { out } = lay(f.data());
    const order = ['zeta', 'omega', 'mid', 'kappa', 'beta', 'alpha'];
    assert.deepEqual(order.slice().sort((a, b) => out.pos.get(a).x - out.pos.get(b).x), order);
    // Switches keep their name order.
    assert.ok(out.pos.get('leaf1').x < out.pos.get('leaf2').x && out.pos.get('leaf5').x < out.pos.get('leaf6').x);
});

test('many pods wrap into rows instead of one very wide line', () => {
    const f = fabric();
    threeTier(f, (role, pod, i) => (role === 'super' ? `ss${i}` : `pod${pod}-${role}${i}`), { pods: 8 });
    const { out } = lay(f.data());
    const pods = out.frames.filter(frame => frame.kind === 'pod');
    assert.equal(pods.length, 8);
    assert.ok(new Set(pods.map(frame => Math.round(frame.y))).size > 1, 'pods on more than one row');
    assert.ok(out.size.w / out.size.h < 6, 'not a strip');
    assertSound(f.data(), out, f.nodes.length);
});

test('hiding endpoints keeps the switches and their structure', () => {
    const f = fabric();
    threeTier(f, (role, pod, i) => (role === 'super' ? `ss${i}` : `p${pod}${role[0]}${i}`), { hosts: 3 });
    const { out } = lay(f.data(), { showEndpoints: false });
    assert.deepEqual(shape(out), [{ nodes: 4 + 3 * 10, pods: [10, 10, 10] }]);
    assertSound(f.data(), out, 34);
});

test('the result does not depend on the order of the input', () => {
    const f = fabric();
    threeTier(f, opaque(), { hosts: 2 });
    const first = lay(f.data()).out;
    const shuffled = { nodes: f.nodes.slice().reverse(), links: f.links.slice().reverse() };
    const second = lay(shuffled).out;
    assert.deepEqual(Array.from(second.pos.entries()).sort(), Array.from(first.pos.entries()).sort());
    assert.deepEqual(second.frames, first.frames);
});

test('labels tell pods apart or fall back to numbers', () => {
    assert.equal(L.sharedPrefix(['ew-p1-spine-01', 'ew-p1-leaf-02']), 'ew-p1');
    assert.equal(L.sharedPrefix(['p1s1', 'p1l4']), 'p1');
    assert.equal(L.sharedPrefix(['leaf01', 'leaf02']), '');
    assert.equal(L.sharedPrefix(['spine1', 'leaf1']), '');
    const f = fabric();
    threeTier(f, opaque());
    assert.deepEqual(lay(f.data()).out.blocks[0].pods.map(pod => pod.label), ['pod 1', 'pod 2', 'pod 3']);
});

// ---------- model and page wiring ----------
test('link states and parallel cables are kept per device pair', () => {
    const f = fabric();
    f.add('a', 1);
    f.add('b', 2);
    f.link('a', 'b');
    f.link('b', 'a', 'yes');
    f.link('a', 'a');                                          // a loop is not drawn
    f.links.push({ srcDevice: 'a', tgtDevice: 'ghost', is_missing: 'no' });
    const model = L.buildModel(f.data());
    assert.equal(model.edges.size, 1);
    const edge = Array.from(model.edges.values())[0];
    assert.deepEqual([edge.cables.length, edge.state], [2, 'missing']);
});

test('the page draws with the shared layout module', () => {
    const page = read('html/topology/v2.html');
    assert.ok(page.includes('<script src="v2-layout.js"></script>'));
    assert.ok(page.includes('const L = window.TopologyV2Layout;'));
    assert.ok(page.includes('L.layout({ nodes: S.nodes, edges: S.edges'));
    assert.ok(read('html/index.html').includes('href="topology/v2.html"'));
});

// ---------- without topology_config.yaml ----------
// The generator marks what it knows: which devices NFA manages, whether a
// configuration rule classified them, and that no configuration file exists.
const unconfigured = (f, isSwitch) => ({
    layerSource: 'builtin',
    nodes: f.nodes.map(node => Object.assign({}, node, {
        layerSortPreference: 9, icon: 'server', managed: isSwitch(node), matched: false })),
    links: f.links,
});

test('a managed device is a switch even when no rule classified it', () => {
    const model = L.buildModel({ nodes: [
        { name: 'sw1', icon: 'server', layerSortPreference: 9, managed: true, matched: false },
        { name: 'srv1', icon: 'server', layerSortPreference: 9, managed: false, matched: false },
        { name: 'bmc-host', icon: 'host', layerSortPreference: 29, managed: true, matched: true },
        { name: 'old-data', icon: 'server', layerSortPreference: 9 },
    ], links: [] });
    const seen = name => [model.nodes.get(name).endpoint, model.nodes.get(name).icon];
    assert.deepEqual(seen('sw1'), [false, 'switch']);
    assert.deepEqual(seen('srv1'), [true, 'server']);
    assert.deepEqual(seen('bmc-host'), [true, 'host']);       // the configuration said so
    assert.deepEqual(seen('old-data'), [true, 'server']);     // data written before these flags
});

test('with no configuration file the rows and pods come from the cabling', () => {
    [opaque(), (role, pod, i) => (role === 'super' ? `ss${i}` : `p${pod}${role[0]}${i}`)].forEach(name => {
        const f = fabric();
        threeTier(f, name, { hosts: 2 });
        const data = unconfigured(f, node => node.icon === 'switch');
        const { model, out } = lay(data);
        assert.equal(out.inferred, true);
        assert.deepEqual(shape(out), [{ nodes: 4 + 3 * (4 + 6 + 12), pods: [22, 22, 22] }]);
        // Four rows in the order of the fabric, although every layer number is 9.
        const rows = layer => new Set(f.nodes.filter(n => n.layerSortPreference === layer).map(n => rowOf(out, n.name)));
        [1, 2, 3, 4].forEach(layer => assert.equal(rows(layer).size, 1));
        [1, 2, 3].forEach(layer => assert.ok(Math.max(...rows(layer)) < Math.min(...rows(layer + 1))));
        assert.equal(Array.from(model.nodes.values()).filter(n => !n.endpoint).length, 4 + 3 * 10);
        assertSound(data, out, f.nodes.length);
    });
});

test('without a cabling plan the rows are the ones the plan would give', () => {
    // No topology.dot, or still the sample one: LLDP sees every cable and
    // the generator calls every one of them unexpected.
    const build = (state) => {
        const f = fabric();
        leafSpine(f, (role, i) => `${role}-${i}`, { spines: 4, leaves: 8, hosts: 2 });
        f.links.forEach(link => { link.is_missing = state; });
        return f;
    };
    const planned = build('no'), bare = build('fail'), sample = build('fail');
    sample.add('ew-p1-spine-01', 1); sample.add('ew-p1-leaf-001', 2);
    sample.link('ew-p1-leaf-001', 'ew-p1-spine-01', 'yes');
    const isSwitch = node => node.icon === 'switch';
    const rows = f => {
        const { out } = lay(unconfigured(f, isSwitch));
        assertSound(f.data(), out, f.nodes.length);
        return ['spine-1', 'leaf-1', 'host-1'].map(name => rowOf(out, name));
    };
    [bare, sample].forEach(f => {
        const [spine, leaf, host] = rows(f);
        assert.ok(spine < leaf && leaf < host, 'spines over leaves over servers');
    });
    assert.deepEqual(rows(bare), rows(planned));
});

test('a new spine that is not in the plan yet stands with the spines', () => {
    const f = fabric();
    const { sp, lf } = leafSpine(f, (role, i) => `${role}-${i}`, { spines: 4, leaves: 8, hosts: 2 });
    f.add('spine-5', 1);
    lf.forEach(leaf => f.link(leaf, 'spine-5', 'fail'));
    const { out } = lay(unconfigured(f, node => node.icon === 'switch'));
    assert.equal(rowOf(out, 'spine-5'), rowOf(out, sp[0]));
    // A plan that lists the servers but no uplink says nothing about the
    // spines: the uplinks LLDP sees are what places them.
    const g = fabric();
    leafSpine(g, (role, i) => `${role}-${i}`, { spines: 4, leaves: 8, hosts: 2 });
    g.links.forEach(link => { if (/^spine/.test(link.tgtDevice)) link.is_missing = 'fail'; });
    const half = lay(unconfigured(g, node => node.icon === 'switch')).out;
    assert.ok(rowOf(half, 'spine-1') < rowOf(half, 'leaf-1') && rowOf(half, 'leaf-1') < rowOf(half, 'host-1'));
    assert.equal(half.blocks.length, 1);
});

test('one wrong cable moves no device and joins no two fabrics', () => {
    [opaque(), (role, plane, i) => `ew-p${plane}-${role}-${i}`].forEach(name => {
        const build = (wrong) => {
            const f = fabric();
            [1, 2].forEach(plane => leafSpine(f, (role, i) => name(role, plane, i),
                { spines: 4, leaves: 8, hosts: 1, layers: [1, 2, 3] }));
            if (wrong) f.link(name('leaf', 1, 1), name('spine', 2, 1), 'fail');
            return f;
        };
        const before = lay(build(false).data()).out, { model, out } = lay(build(true).data());
        assert.equal(out.blocks.length, 2);
        assert.deepEqual(shape(out), shape(before));
        before.pos.forEach((p, device) => assert.deepEqual(out.pos.get(device), p));
        // It is a finding all the same: drawn, and counted on both devices.
        const wrong = Array.from(model.edges.values()).filter(edge => edge.stray);
        assert.equal(wrong.length, 1);
        assert.equal(wrong[0].state, 'unexpected');
        assert.equal(out.adj.get(wrong[0].a).filter(item => item.other === wrong[0].b).length, 1);
    });
});

test('one firewall on a border does not pull the border down to the leaves', () => {
    const f = fabric();
    const { sp } = leafSpine(f, (role, i) => `${role}${i}`, { spines: 4, leaves: 4, hosts: 2 });
    f.add('border1', 1);
    sp.forEach(spine => f.link('border1', spine));
    f.link(f.add('fw1', 1, 'firewall'), 'border1');
    const { out } = lay(unconfigured(f, node => node.icon === 'switch'));
    assert.ok(rowOf(out, 'border1') < rowOf(out, 'spine1'));
    assert.ok(rowOf(out, 'spine1') < rowOf(out, 'leaf1'));
    assert.ok(rowOf(out, 'leaf1') < rowOf(out, 'host1'));
    assert.equal(rowOf(out, 'fw1'), rowOf(out, 'host1'));
});

test('a configuration file keeps deciding the rows when it exists', () => {
    const f = fabric();
    leafSpine(f, (role, i) => `${role}${i}`, { hosts: 1, layers: [5, 3, 1] });   // upside down on purpose
    const data = { layerSource: 'config', nodes: f.nodes.map(node => Object.assign({ managed: node.icon === 'switch', matched: true }, node)), links: f.links };
    const { out } = lay(data);
    assert.equal(out.inferred, false);
    assert.ok(rowOf(out, 'host1') < rowOf(out, 'leaf1') && rowOf(out, 'leaf1') < rowOf(out, 'spine1'));
});

// ---------- Wide ----------
// Three fabrics whose layers sit far apart, as a topology_config.yaml gives them.
const threeFabrics = () => {
    const f = fabric();
    leafSpine(f, (role, i) => `oob-${role}-${i}`, { spines: 2, leaves: 8, layers: [1, 2, 3] });
    leafSpine(f, (role, i) => `fe-${role}-${i}`, { spines: 4, leaves: 8, hosts: 1, layers: [11, 12, 13] });
    leafSpine(f, (role, i) => `be-${role}-${i}`, { spines: 4, leaves: 16, hosts: 1, layers: [21, 22, 23] });
    return f;
};

test('Wide stands the fabrics side by side; fitted, they are stacked to fill the window', () => {
    const f = threeFabrics();
    const blockRows = out => new Set(out.frames.filter(frame => frame.kind === 'block').map(frame => Math.round(frame.y))).size;
    const fitted = lay(f.data(), { viewW: 1500, viewH: 800 }).out;
    const wide = lay(f.data(), { viewW: 1500, viewH: 800, wide: true }).out;
    assert.ok(blockRows(fitted) > 1, 'the fitted drawing wraps its fabrics');
    assert.ok(wide.size.w > fitted.size.w);
    // The same devices in the same fabrics, in the same order from left to right.
    assert.deepEqual(shape(wide), shape(fitted));
    const blocks = wide.frames.filter(frame => frame.kind === 'block');
    blocks.forEach((frame, i) => { if (i) assert.ok(frame.x >= blocks[i - 1].x + blocks[i - 1].w, 'beside the one before'); });
    assertSound(f.data(), wide, f.nodes.length);
    // The width of the window plays no part in it.
    assert.deepEqual(lay(f.data(), { viewW: 600, viewH: 800, wide: true }).out.size, wide.size);
});

// ---------- Fit: a window that is taller than the drawing ----------
// The drawing as it is before its rows are opened.
const CLOSED = { fitGapMax: 0, fitBlockGapMax: 0 };
const zoom = (out, w, h) => L.viewFor(out.size, { w, h }, false, 0).k;

test('a fitted drawing that is lower than its window opens its rows to the height of it', () => {
    const f = threeFabrics();
    for (const [w, h] of [[1500, 1100], [1000, 900], [1640, 990]]) {
        const closed = lay(f.data(), { viewW: w, viewH: h, geo: CLOSED }).out;
        const out = lay(f.data(), { viewW: w, viewH: h }).out;
        // It was as wide as the window and left the rest of the height empty.
        assert.ok(closed.size.h * zoom(closed, w, h) < 0.9 * h, `${w}x${h}: room to spare before`);
        // The same size on screen, the same fabrics beside and below each other, the same columns.
        assert.equal(out.size.w, closed.size.w);
        assert.equal(zoom(out, w, h), zoom(closed, w, h));
        closed.pos.forEach((p, name) => assert.equal(out.pos.get(name).x, p.x, name));
        const order = o => Array.from(o.pos.keys()).sort((a, b) => o.pos.get(a).y - o.pos.get(b).y || L.natural(a, b));
        assert.deepEqual(new Set(order(out).map(name => Math.round(out.pos.get(name).y))).size,
            new Set(order(closed).map(name => Math.round(closed.pos.get(name).y))).size, 'as many rows');
        // All of the height is used, and nothing of the drawing is outside the window.
        const shown = out.size.h * zoom(out, w, h);
        assert.ok(shown <= h + 0.01 && shown > h - 2, `${w}x${h}: ${shown} of ${h}`);
        assertSound(f.data(), out, f.nodes.length);
    }
});

test('the rows of a fitted drawing are opened no further than a link is easy to follow', () => {
    const f = fabric();
    leafSpine(f, (role, i) => `fe-${role}-${i}`, { spines: 4, leaves: 8, hosts: 1, layers: [1, 2, 3] });
    const step = out => rowOf(out, 'fe-leaf-1') - rowOf(out, 'fe-spine-1');
    const closed = lay(f.data(), { viewW: 900, viewH: 3000, geo: CLOSED }).out;
    const tall = lay(f.data(), { viewW: 900, viewH: 3000 }).out;
    const k = zoom(tall, 900, 3000);
    assert.ok(step(closed) <= L.GEO.nodeH + L.GEO.tierGapMax);
    // The limit is a distance in the window: fitGapMax between two rows as they are shown.
    assert.ok(Math.abs((step(tall) - L.GEO.nodeH) * k - L.GEO.fitGapMax) < 0.01, String(step(tall)));
    assert.ok(tall.size.h * k < 3000);
    // So a drawing that is shown small opens further, in its own measure, than one shown large.
    const small = lay(f.data(), { viewW: 400, viewH: 3000 }).out;
    assert.ok(zoom(small, 400, 3000) < k && step(small) > step(tall));
    assert.ok(Math.abs((step(small) - L.GEO.nodeH) * zoom(small, 400, 3000) - L.GEO.fitGapMax) < 0.01);
    // Fabrics that stand below each other move apart as well, within their own limit.
    const three = threeFabrics();
    const tops = out => out.frames.filter(frame => frame.kind === 'block').map(frame => [frame.y, frame.y + frame.h]);
    const gaps = out => tops(out).slice(1).map((span, i) => span[0] - tops(out)[i][1]).filter(gap => gap > 0);
    const stacked = lay(three.data(), { viewW: 700, viewH: 4000 }).out;
    assert.ok(gaps(stacked).length > 0);
    gaps(stacked).forEach(gap => assert.ok(
        Math.abs(gap * zoom(stacked, 700, 4000) - L.GEO.fitBlockGapMax) < 0.01, String(gap)));
    gaps(lay(three.data(), { viewW: 700, viewH: 4000, geo: CLOSED }).out)
        .forEach(gap => assert.ok(Math.abs(gap - L.GEO.blockGapY) < 0.01, String(gap)));
});

test('a fitted drawing that is as tall as its window stays as it is', () => {
    const f = threeFabrics();
    // A low, wide window: the height decides the size, there is nothing to open.
    for (const [w, h] of [[2400, 500], [1500, 300]]) {
        const closed = lay(f.data(), { viewW: w, viewH: h, geo: CLOSED }).out;
        const out = lay(f.data(), { viewW: w, viewH: h }).out;
        assert.ok(closed.size.h * zoom(closed, w, h) > h - 0.01);
        assert.deepEqual(out.size, closed.size);
        assert.deepEqual(Array.from(out.pos.entries()), Array.from(closed.pos.entries()));
    }
});

test('pods keep the rows they were wrapped into when the drawing is opened', () => {
    const f = fabric();
    threeTier(f, (role, pod, i) => (role === 'super' ? `ss-${i}` : `p${pod}-${role}-${i}`), { pods: 8 });
    for (const [w, h] of [[900, 1500], [1400, 1200]]) {
        const closed = lay(f.data(), { viewW: w, viewH: h, geo: CLOSED }).out;
        const out = lay(f.data(), { viewW: w, viewH: h }).out;
        const podRows = o => new Set(o.frames.filter(frame => frame.kind === 'pod').map(frame => Math.round(frame.y))).size;
        assert.equal(podRows(out), podRows(closed));
        assert.equal(out.size.w, closed.size.w);
        assert.ok(out.size.h >= closed.size.h);
        assert.ok(out.size.h * zoom(out, w, h) <= h + 0.01);
        assertSound(f.data(), out, f.nodes.length);
    }
});

test('the page fits the drawing above the hint line', () => {
    const page = read('html/topology/v2.html');
    assert.ok(page.includes("const box = topo.getBoundingClientRect(), hint = $('hint').getBoundingClientRect();"));
    assert.ok(page.includes('const strip = hint.height ? Math.max(0, box.bottom - hint.top + 4) : 0;'));
    assert.ok(page.includes('return { w: box.width, h: Math.max(0, box.height - strip) };'));
    // That layout and view are given the same box, also when the toolbar
    // wraps: test_topology_v2_page.mjs.
    // The same limits in the layout and in the view.
    const source = read('html/topology/v2-layout.js');
    assert.ok(source.includes('const shown = clamp(best.scale, FIT_ZOOM.min, FIT_ZOOM.max);'));
    assert.ok(source.includes(': clamp(Math.min(box.w / size.w, box.h / size.h), FIT_ZOOM.min, FIT_ZOOM.max);'));
});

test('Wide draws every fabric on the same rows, counted from the bottom', () => {
    const f = threeFabrics();
    // A fourth fabric with a layer more than the others.
    threeTier(f, (role, pod, i) => (role === 'super' ? `core-ss-${i}` : `core-p${pod}-${role}-${i}`),
        { pods: 2, layers: [31, 32, 33, 34], hosts: 1 });
    const { out } = lay(f.data(), { viewH: 900, wide: true });
    const row = name => rowOf(out, name);
    // Servers on one line, the switches that serve them on the next, and so on.
    assert.equal(new Set(['fe-host-1', 'be-host-1', 'core-p1-host-11'].map(row)).size, 1);
    assert.equal(new Set(['oob-leaf-1', 'fe-leaf-1', 'be-leaf-1', 'core-p1-leaf-1', 'core-p2-leaf-1'].map(row)).size, 1);
    assert.equal(new Set(['oob-spine-1', 'fe-spine-1', 'be-spine-1', 'core-p1-spine-1'].map(row)).size, 1);
    // A fabric with no servers starts beside the leaves, not beside the servers.
    assert.ok(row('oob-leaf-1') < row('fe-host-1'));
    // The fabric with a layer more rises above the others, and the rows are evenly apart.
    const levels = [row('core-ss-1'), row('fe-spine-1'), row('fe-leaf-1'), row('fe-host-1')];
    assert.ok(levels[0] < levels[1]);
    const steps = levels.slice(1).map((y, i) => y - levels[i]);
    assert.ok(steps.every(step => Math.abs(step - steps[0]) < 0.01), 'even steps');
    const tops = Object.fromEntries(out.frames.filter(frame => frame.kind === 'block').map(frame => [frame.label, frame.y]));
    assert.ok(tops.core < tops.fe && tops.fe === tops.be);
    assertSound(f.data(), out, f.nodes.length);
});

test('Wide spreads its rows over the height of the window, within what reads well', () => {
    const f = threeFabrics();
    const step = out => rowOf(out, 'fe-leaf-1') - rowOf(out, 'fe-spine-1');
    // Room to spare: the rows stand no further apart than a link is easy to follow.
    const tall = lay(f.data(), { viewH: 1600, wide: true }).out;
    assert.equal(step(tall), L.GEO.nodeH + L.GEO.wideGapMax);
    assert.ok(tall.size.h < 1600);
    // The window decides: the drawing is as high as it is.
    const fitting = lay(f.data(), { viewH: 600, wide: true }).out;
    assert.ok(Math.abs(fitting.size.h - 600) < 0.01);
    // Too low a window: the rows keep the distance they have in the fitted drawing.
    const low = lay(f.data(), { viewH: 240, wide: true }).out;
    assert.equal(step(low), L.GEO.nodeH + L.GEO.tierGap);
    assert.ok(low.size.h > 240);
});

test('Wide keeps the pods of a fabric side by side and frames them', () => {
    const f = fabric();
    threeTier(f, (role, pod, i) => (role === 'super' ? `ss${i}` : `pod${pod}-${role}${i}`), { pods: 8, hosts: 1 });
    const { out } = lay(f.data(), { wide: true });
    const pods = out.frames.filter(frame => frame.kind === 'pod');
    const block = out.frames.find(frame => frame.kind === 'block');
    assert.equal(pods.length, 8);
    assert.equal(new Set(pods.map(frame => Math.round(frame.y))).size, 1);
    pods.forEach((frame, i) => {
        if (i) assert.ok(frame.x >= pods[i - 1].x + pods[i - 1].w, 'beside the one before');
        assert.ok(frame.x >= block.x && frame.x + frame.w <= block.x + block.w && frame.y > block.y
            && frame.y + frame.h < block.y + block.h, 'inside the fabric');
    });
    // The devices of a pod are inside its frame; the super-spines are above all of them.
    const first = pods[0];
    ['pod1-spine1', 'pod1-leaf6', 'pod1-host11'].forEach(name => {
        const p = out.pos.get(name);
        assert.ok(p.x - p.w / 2 >= first.x && p.x + p.w / 2 <= first.x + first.w
            && p.y - p.h / 2 >= first.y && p.y + p.h / 2 <= first.y + first.h, name);
    });
    assert.ok(rowOf(out, 'ss1') < first.y);
    assertSound(f.data(), out, f.nodes.length);
});

test('a row too long for one line is wrapped, and the rows below make room', () => {
    const f = fabric();
    leafSpine(f, (role, i) => `a-${role}-${i}`, { spines: 2, leaves: 40, hosts: 1, layers: [1, 2, 3] });
    leafSpine(f, (role, i) => `b-${role}-${i}`, { spines: 2, leaves: 4, hosts: 1, layers: [11, 12, 13] });
    const { out } = lay(f.data(), { wide: true });
    assert.ok(rowOf(out, 'a-leaf-40') > rowOf(out, 'a-leaf-1'), 'forty leaves take two lines');
    assert.equal(rowOf(out, 'a-leaf-1'), rowOf(out, 'b-leaf-1'));
    assert.equal(rowOf(out, 'a-host-1'), rowOf(out, 'b-host-1'));
    assert.ok(rowOf(out, 'b-host-1') > rowOf(out, 'a-leaf-40'));
    assertSound(f.data(), out, f.nodes.length);
});

test('a wrapped row does not split two switches numbered as a pair', () => {
    // 18 leaves on two lines: ten and eight, not nine and nine.
    for (const leaves of [18, 22, 26, 34, 50]) {
        const f = fabric();
        leafSpine(f, (role, i) => `${role}-${i}`, { spines: 2, leaves, hosts: 0 });
        const { out } = lay(f.data());
        for (let i = 1; i < leaves; i += 2) {
            assert.equal(rowOf(out, `leaf-${i}`), rowOf(out, `leaf-${i + 1}`), `leaf-${i} of ${leaves}`);
        }
        assertSound(f.data(), out, f.nodes.length);
    }
});

test('the first view shows all of a fitted drawing and a wide one at a size that reads', () => {
    const box = { w: 1600, h: 900 };
    const fitted = L.viewFor({ w: 2324, h: 1398 }, box, false);
    assert.ok(2324 * fitted.k <= box.w + 0.01 && 1398 * fitted.k <= box.h + 0.01, 'all of it is in the window');
    assert.ok(Math.abs(fitted.x - (box.w - 2324 * fitted.k) / 2) < 0.01, 'centred');
    // Wide and as high as the window: the size it is drawn in.
    assert.deepEqual(L.viewFor({ w: 5721, h: 900 }, box, true), { x: 0, y: 0, k: 1 });
    // The fabric to look at first is in the middle of the window ...
    assert.deepEqual(L.viewFor({ w: 5721, h: 900 }, box, true, 2672), { x: 800 - 2672, y: 0, k: 1 });
    // ... as far as the edges of the drawing allow.
    assert.equal(L.viewFor({ w: 5721, h: 900 }, box, true, 300).x, 0);
    assert.equal(L.viewFor({ w: 5721, h: 900 }, box, true, 5600).x, 1600 - 5721);
    // A little taller than the window: smaller, so that its height is in view.
    const taller = L.viewFor({ w: 5000, h: 1000 }, box, true, 2500);
    assert.equal(taller.k, 0.9);
    assert.equal(taller.y, 0);
    assert.equal(taller.x, 800 - 2500 * 0.9);
    // Much taller: never smaller than text can be read at; the rest is below.
    assert.equal(L.viewFor({ w: 5000, h: 3000 }, box, true).k, 0.8);
    // Narrower than the window: in the middle of it, whatever is to be looked at first.
    assert.deepEqual(L.viewFor({ w: 800, h: 400 }, box, true, 100), { x: 400, y: 250, k: 1 });
    // Nothing drawn, or a window that is not there yet.
    assert.deepEqual(L.viewFor({ w: 0, h: 0 }, box, true), { x: 0, y: 0, k: 1 });
    assert.deepEqual(L.viewFor({ w: 100, h: 100 }, { w: 0, h: 0 }, false), { x: 0, y: 0, k: 1 });
});

test('Wide looks first at the fabric with the most rows', () => {
    const f = threeFabrics();
    threeTier(f, (role, pod, i) => (role === 'super' ? `core-ss-${i}` : `core-p${pod}-${role}-${i}`),
        { pods: 2, layers: [31, 32, 33, 34], hosts: 1 });
    const { out } = lay(f.data(), { wide: true });
    const core = out.frames.find(frame => frame.kind === 'block' && frame.label === 'core');
    assert.equal(out.focus, core.x + core.w / 2);
    assert.equal(lay(f.data(), {}).out.focus, undefined);
});

test('the page has a Wide button beside Fit and remembers the choice', () => {
    const page = read('html/topology/v2.html');
    assert.ok(page.includes('<button type="button" id="btn-wide"'));
    assert.ok(page.indexOf('id="btn-fit"') < page.indexOf('id="btn-wide"'));
    assert.ok(page.includes('viewW: box.w, viewH: box.h, wide: S.prefs.wide }'));
    assert.ok(page.includes('L.viewFor(S.size, box, S.prefs.wide, S.focus);'));
    assert.ok(page.includes('S.focus = out.focus;'));
    assert.ok(page.includes("$('btn-fit').addEventListener('click', () => setWide(false));"));
    assert.ok(page.includes("$('btn-wide').addEventListener('click', () => setWide(true));"));
    assert.ok(page.includes("if (typeof saved.wide === 'boolean') S.prefs.wide = saved.wide;"));
    assert.ok(page.includes("$('btn-wide').setAttribute('aria-pressed', String(S.prefs.wide));"));
});
