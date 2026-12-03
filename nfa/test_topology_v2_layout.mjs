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
    assert.equal(blockRows(wide), 1);
    assert.ok(blockRows(fitted) > 1, 'the fitted drawing wraps its fabrics');
    assert.ok(wide.size.h < fitted.size.h && wide.size.w > fitted.size.w);
    // The same devices in the same fabrics, in the same order from left to right.
    assert.deepEqual(shape(wide), shape(fitted));
    const left = wide.frames.filter(frame => frame.kind === 'block').map(frame => frame.x);
    assert.deepEqual(left, left.slice().sort((a, b) => a - b));
    assertSound(f.data(), wide, f.nodes.length);
    // The width of the window plays no part in it.
    assert.deepEqual(lay(f.data(), { viewW: 600, viewH: 800, wide: true }).out.size, wide.size);
});

test('Wide keeps the pods of a fabric on one row', () => {
    const f = fabric();
    threeTier(f, (role, pod, i) => (role === 'super' ? `ss${i}` : `pod${pod}-${role}${i}`), { pods: 8 });
    const { out } = lay(f.data(), { wide: true });
    const pods = out.frames.filter(frame => frame.kind === 'pod');
    assert.equal(pods.length, 8);
    assert.equal(new Set(pods.map(frame => Math.round(frame.y))).size, 1);
    assertSound(f.data(), out, f.nodes.length);
});

test('the first view shows all of a fitted drawing and a wide one at a size that reads', () => {
    const box = { w: 1600, h: 900 };
    const fitted = L.viewFor({ w: 2324, h: 1398 }, box, false);
    assert.ok(2324 * fitted.k <= box.w + 0.01 && 1398 * fitted.k <= box.h + 0.01, 'all of it is in the window');
    assert.ok(Math.abs(fitted.x - (box.w - 2324 * fitted.k) / 2) < 0.01, 'centred');
    // Wide and lower than the window: the size it is drawn in, from its left edge.
    assert.deepEqual(L.viewFor({ w: 5721, h: 689 }, box, true), { x: 0, y: (900 - 689) / 2, k: 1 });
    // A little taller than the window: smaller, so that its height is in view.
    const taller = L.viewFor({ w: 5000, h: 1000 }, box, true);
    assert.equal(taller.k, 0.9);
    assert.equal(taller.y, 0);
    // Much taller: never smaller than text can be read at; the rest is below.
    assert.equal(L.viewFor({ w: 5000, h: 3000 }, box, true).k, 0.8);
    // Narrower than the window: in the middle of it.
    assert.deepEqual(L.viewFor({ w: 800, h: 400 }, box, true), { x: 400, y: 250, k: 1 });
    // Nothing drawn, or a window that is not there yet.
    assert.deepEqual(L.viewFor({ w: 0, h: 0 }, box, true), { x: 0, y: 0, k: 1 });
    assert.deepEqual(L.viewFor({ w: 100, h: 100 }, { w: 0, h: 0 }, false), { x: 0, y: 0, k: 1 });
});

test('the page has a Wide button beside Fit and remembers the choice', () => {
    const page = read('html/topology/v2.html');
    assert.ok(page.includes('<button type="button" id="btn-wide"'));
    assert.ok(page.indexOf('id="btn-fit"') < page.indexOf('id="btn-wide"'));
    assert.ok(page.includes('viewW: box.width, viewH: box.height, wide: S.prefs.wide }'));
    assert.ok(page.includes('S.view = L.viewFor(S.size, { w: box.width, h: box.height }, S.prefs.wide);'));
    assert.ok(page.includes("$('btn-fit').addEventListener('click', () => setWide(false));"));
    assert.ok(page.includes("$('btn-wide').addEventListener('click', () => setWide(true));"));
    assert.ok(page.includes("if (typeof saved.wide === 'boolean') S.prefs.wide = saved.wide;"));
    assert.ok(page.includes("$('btn-wide').setAttribute('aria-pressed', String(S.prefs.wide));"));
});
