// Pure graph tests. Run with node --test nfa/test_topology_v3_tools.mjs.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const V = require('../html/topology/v3-layout.js');
const T = require('../html/topology/v3-tools.js');

test('nobody looked at the cable of a server whose switch was not read', () => {
    // All sixteen servers of a plane were red, and one had a fault
    const nodes = [{ name: 'gpu-a', endpoint: true }, { name: 'leaf-1' }, { name: 'leaf-2' }, { name: 'gpu-b', endpoint: true }];
    const model = { nodes: new Map([['leaf-1', { unreachable: true }], ['leaf-2', { unreachable: false }]]) };
    const unread = (a, b, state = 'missing') => T.unread(model, nodes, { a, b, state });
    assert.deepEqual([unread(0, 1), unread(1, 0), unread(0, 3)], [true, true, true]);
    assert.deepEqual([unread(0, 2), unread(1, 2), unread(0, 1, 'unexpected'), unread(0, 1, 'ok')], [false, false, false, false]);
});

function graph() {
    const nodes = [], links = [];
    return {
        add(name, layer, icon = 'switch', extra = {}) {
            nodes.push({ name, icon, layerSortPreference: layer, ...extra });
            return name;
        },
        link(srcDevice, tgtDevice, state = 'no') {
            links.push({ srcDevice, tgtDevice, srcIfName: 'p' + links.length, tgtIfName: 'q' + links.length, is_missing: state });
        },
        draw(options) {
            const model = L.buildModel({ nodes, links });
            return { model, lay: V.layout(model, options), facets: V.facets(model) };
        },
    };
}

// Two planes, one with an extra rail. The two servers on rail 1 also
// share an in-band switch. Neither server should pull that switch into EW.
function planes(options) {
    const g = graph();
    const a = g.add('gpu-a', 8, 'server'), b = g.add('gpu-b', 8, 'server'), c = g.add('gpu-c', 8, 'server');
    for (const plane of [1, 2]) {
        const prefix = 'ew-p' + plane;
        const spine = g.add(prefix + '-spine-01', 1);
        for (const rail of plane === 1 ? [10, 2, 1] : [2, 1]) {
            const leaf = g.add(prefix + '-leaf-' + rail, 2);
            g.link(spine, leaf);
            if (rail === 1) { g.link(a, leaf); g.link(leaf, b); }
            if (rail === 2) g.link(c, leaf);
        }
    }
    const ns = g.add('ns-leaf', 6, 'switch', { group: 'In-band' });
    g.link(ns, a); g.link(ns, b);
    g.link(ns, g.add('cpu', 8, 'host'));
    g.link(a, g.add('endpoint-only', 8, 'host'));
    return g.draw(options);
}

const names = (lay) => lay.nodes.map((n) => n.name).sort();
const trace = (model, lay, from, to, options) => T.trace(model, lay, lay.at.get(from), lay.at.get(to), options);

test('rail choices depend on the selected plane and use natural order', () => {
    const { lay, facets } = planes();
    for (const scope of ['', 'planes', 'block:EW-P1']) assert.deepEqual(T.rails(lay, facets, scope), ['1', '2', '10']);
    assert.deepEqual(T.rails(lay, facets, 'block:EW-P2'), ['1', '2']);
    for (const scope of ['block:In-band', 'block:absent']) assert.deepEqual(T.rails(lay, facets, scope), []);
});

test('a filtered view keeps positions and remaps every edge to the correct visible devices', () => {
    const { model, lay, facets } = planes();
    const all = T.view(lay, facets, '', '', true);
    assert.deepEqual(names(all), names(lay));
    assert.deepEqual(all.edges, lay.edges);
    const single = T.view(lay, facets, 'block:EW-P2', '1', true);
    assert.deepEqual(names(single), ['ew-p2-leaf-1', 'ew-p2-spine-01', 'gpu-a', 'gpu-b']);
    assert.equal(single.edges.length, 3);
    assert.deepEqual([...single.active].map((i) => single.blocks[i].label), ['EW-P2']);
    single.nodes.forEach((n, i) => {
        assert.equal(single.at.get(n.name), i);
        const original = lay.nodes[lay.at.get(n.name)];
        assert.deepEqual([n.x, n.y, n.z], [original.x, original.y, original.z]);
        [n.x, n.y, n.z].forEach((value, k) => assert.ok(single.box.min[k] <= value && value <= single.box.max[k]));
    });
    single.edges.forEach((e) => {
        const original = model.edges.get(e.key);
        assert.equal(single.nodes[e.a].name, original.a);
        assert.equal(single.nodes[e.b].name, original.b);
    });
    assert.deepEqual(names(T.view(lay, facets, 'block:In-band', '', true)), ['cpu', 'gpu-a', 'gpu-b', 'ns-leaf']);
    assert.deepEqual(names(T.view(lay, facets, '', '10', true)), ['ew-p1-leaf-10', 'ew-p1-spine-01']);
    assert.deepEqual(names(T.view(lay, facets, 'planes', '10', true)), ['ew-p1-leaf-10', 'ew-p1-spine-01']);
    assert.equal(trace(model, all, 'gpu-a', 'gpu-b').result.count, 3);
    assert.equal(trace(model, T.view(lay, facets, 'planes', '', true), 'gpu-a', 'gpu-b').result.count, 2);
    assert.equal(trace(model, single, 'gpu-a', 'gpu-b').result.count, 1);
});

test('a conflicting shortcut on rail 1 cannot hide a valid path or a missing cable on rail 2', () => {
    for (const missing of [false, true]) {
        const nodes = [], links = [];
        const core = 'ew-p1-core-1';
        const link = (srcDevice, tgtDevice, is_missing = 'no', conflict = false) =>
            links.push({ srcDevice, tgtDevice, is_missing, conflict });
        nodes.push({ name: core, icon: 'switch' });
        for (const id of [1, 2, 3]) {
            const leaf = 'ew-p1-leaf-su' + id + '-r' + (id === 1 ? 1 : 2);
            const spine = 'ew-p1-spine-' + id;
            nodes.push({ name: leaf, icon: 'switch' }, { name: spine, icon: 'switch' },
                { name: 'gpu-' + id, icon: 'server' });
            link('gpu-' + id, leaf);
            link(leaf, spine);
            link(spine, core, missing && id === 2 ? 'yes' : 'no');
            if (id === 1) link(leaf, core, 'fail', true);
        }
        const model = L.buildModel({ nodes, links, layerSource: 'builtin' });
        const lay = V.layout(model);
        assert.ok(lay.edges.some(e => e.state === 'unexpected'));
        const view = T.view(lay, V.facets(model), 'planes', '2', true);
        assert.ok(view.at.has(core));
        assert.equal(view.edges.filter(e => e.state === 'missing').length, missing ? 1 : 0);
        assert.equal(trace(model, view, 'gpu-2', 'gpu-3', { verified: true }).result?.count || 0, missing ? 0 : 1);
    }
});

test('a shallower rail cannot hide a transit core from a deeper rail', () => {
    for (const extra of [true, false]) {
        const g = graph();
        const core = g.add('ew-p1-core-1', 1);
        for (const id of [1, 2, 3]) {
            const leaf = g.add('ew-p1-leaf-su' + id + '-r' + (id === 1 ? 1 : 2), 4);
            g.link(g.add('gpu-' + id, 5, 'server'), leaf);
            if (id === 1) g.link(leaf, core);
            else {
                const spine = g.add('ew-p1-spine-' + id, 2);
                g.link(spine, core);
                const mid = extra ? g.add('ew-p1-mid-' + id, 3) : spine;
                if (extra) g.link(spine, mid);
                g.link(mid, leaf);
            }
        }
        const model = { ...g.draw().model, inferLayers: true };
        const view = T.view(V.layout(model), V.facets(model), 'planes', '2', true);
        assert.ok(view.at.has(core));
        assert.ok(!view.at.has('gpu-1'));
        assert.equal(trace(model, view, 'gpu-2', 'gpu-3', { verified: true }).result.hops, extra ? 8 : 6);
    }
});

test('a rail retains its own upstream faults without crossing a shared core to an unrelated spine', () => {
    for (const shared of [false, true]) {
        const g = graph();
        if (shared) g.add('ew-p1-core-1', 1);
        for (const id of [1, 2]) {
            const leaf = g.add('ew-p1-leaf-' + id, 3);
            const spine = g.add('ew-p1-spine-' + id, 2, 'switch', { unreachable: id === 2 });
            g.link(g.add('gpu-' + id, 4, 'server'), leaf);
            g.link(spine, leaf);
            if (shared) g.link(spine, 'ew-p1-core-1');
        }
        const { model, lay, facets } = g.draw();
        const rail = (id) => T.view(lay, facets, 'block:EW-P1', id, true);
        const one = rail('1'), two = rail('2');
        const kept = ['ew-p1-leaf-1', 'ew-p1-spine-1', 'gpu-1'];
        if (shared) kept.unshift('ew-p1-core-1');
        assert.deepEqual(names(one), kept);
        assert.deepEqual(V.stops(model, one), []);
        assert.deepEqual(V.stops(model, two).map((stop) => two.nodes[stop.at].name), ['ew-p1-spine-2']);
    }
});

test('rail membership includes missing uplinks and works with inferred flat layouts', () => {
    const g = graph();
    for (const id of [1, 2]) g.link(g.add('ew-p1-leaf-' + id, 1), g.add('ew-p1-spine-' + id, 1), 'yes');
    const { model, lay, facets } = g.draw({ showEndpoints: false });
    const one = T.view(lay, facets, 'planes', '1', true);
    assert.deepEqual(names(one), ['ew-p1-leaf-1', 'ew-p1-spine-1']);
    assert.equal(one.edges[0].state, 'missing');
    assert.equal(one.edges[0].connected, false);
    assert.equal(V.stops(model, one).length, 1);
});

test('a plane retains every rail and its missing uplinks when leaf layers differ', () => {
    const g = graph();
    g.add('gpu-01', 4, 'server');
    g.add('spine', 1, 'switch', { group: 'EW-P1' });
    for (const [rail, name] of [[1, 'leaf-a'], [2, 'leaf-b']]) {
        g.add(name, rail + 1, 'switch', { group: 'EW-P1/Rail ' + rail });
        g.link('spine', name, rail === 2 ? 'yes' : 'no');
        g.link(name, 'gpu-01');
    }
    const { model, lay, facets } = g.draw();
    assert.ok(!lay.nodes[lay.at.get('gpu-01')].shared);
    assert.equal(lay.marks.length, 0);
    for (const scope of ['planes', 'block:EW-P1']) {
        assert.deepEqual(T.rails(lay, facets, scope), ['1', '2']);
        for (const rail of ['', '2']) {
            const view = T.view(lay, facets, scope, rail, true);
            assert.deepEqual(names(view), ['gpu-01', ...(!rail ? ['leaf-a'] : []), 'leaf-b', 'spine']);
            assert.deepEqual(V.stops(model, view).map((stop) => stop.state), ['missing']);
        }
    }
    g.link('gpu-01', g.add('leaf-c', 3, 'switch', { group: 'EW-P2/Rail 1' }));
    const both = g.draw().lay;
    assert.deepEqual(both.nodes[both.at.get('gpu-01')].planes, ['EW-P1', 'EW-P2']);
});

test('explicit rail groups work on ToR devices regardless of their name or depth', () => {
    for (const [top, a, b] of [[1, 2, 2], [2, 2, 2], [1, 2, 3]]) {
        const g = graph();
        g.add('spine', top, 'switch', { group: 'EW-P1' });
        g.link('spine', g.add('tor-A', a, 'switch', { group: 'EW-P1/Rail 7' }));
        g.link('spine', g.add('tor-B', b, 'switch', { group: 'EW-P1/Rail 8' }));
        const { lay, facets } = g.draw();
        assert.deepEqual(T.rails(lay, facets, 'planes'), ['7', '8']);
        assert.deepEqual(names(T.view(lay, facets, 'block:EW-P1', '7', true)), ['spine', 'tor-A']);
    }
});

test('explicit rails under a generic EW group keep the plane from the switch name', () => {
    const g = graph();
    g.add('ew-p1-spine', 1, 'switch', { group: 'EW' });
    g.link('ew-p1-spine', g.add('ew-p1-tor-r7', 2, 'switch', { group: 'EW/Rail 7' }), 'yes');
    g.link('ew-p1-spine', g.add('ew-p1-tor-r8', 2, 'switch', { group: 'EW/Rail 8' }));
    g.add('ew-p1-tor-r9', 2, 'switch', { group: 'EW/Named pod' });
    const { model, lay, facets } = g.draw();
    const view = T.view(lay, facets, 'planes', '', true);
    assert.deepEqual(names(view), ['ew-p1-spine', 'ew-p1-tor-r7', 'ew-p1-tor-r8']);
    assert.deepEqual(T.rails(lay, facets, 'planes'), ['7', '8']);
    assert.deepEqual(V.stops(model, view).map(stop => stop.state), ['missing']);
    assert.deepEqual(names(T.view(lay, facets, 'block:EW-P1', '7', true)), ['ew-p1-spine', 'ew-p1-tor-r7']);
});

test('named ToR rails survive flat or uneven layers without claiming a spine', () => {
    for (const [top, a, b] of [[1, 2, 2], [1, 1, 1], [1, 2, 3]]) {
        const g = graph(), extra = { group: 'EW-P1' };
        g.add('ew-p1-spine-r1', top, 'switch', extra);
        g.link('ew-p1-spine-r1', g.add('ew-p1-tor-r7', a, 'switch', extra));
        g.link('ew-p1-spine-r1', g.add('ew-p1-tor-r8', b, 'switch', extra));
        const { lay, facets } = g.draw();
        assert.deepEqual(T.rails(lay, facets, 'planes'), ['7', '8']);
        for (const id of ['7', '8']) {
            assert.deepEqual(names(T.view(lay, facets, 'planes', id, true)), ['ew-p1-spine-r1', 'ew-p1-tor-r' + id]);
        }
    }
});

test('a rack number inside an upstream name cannot hide its missing rail cable', () => {
    for (const suffix of ['', '.dc1.example']) {
        const g = graph();
        const upper = g.add('ew-p1-r12-sw01' + suffix, 1);
        for (const id of [7, 8]) g.link(upper, g.add('ew-p1-tor-r' + id + suffix, 2), id === 7 ? 'yes' : 'no');
        const { model, lay, facets } = g.draw();
        const view = T.view(lay, facets, 'planes', '7', true);
        assert.deepEqual(facets.rails, ['7', '8']);
        assert.deepEqual(names(view), [upper, 'ew-p1-tor-r7' + suffix]);
        assert.deepEqual(V.stops(model, view).map((stop) => stop.state), ['missing']);
    }
});

test('a rack or role in the DNS domain cannot create a rail or hide an upstream fault', () => {
    for (const suffix of ['.r12.site.test', '.core.site.test']) {
        for (const explicit of [true, false]) {
            const g = graph();
            const upper = g.add('ew-p1-sw01' + suffix, 1);
            for (const id of [7, 8]) {
                const attrs = explicit ? { group: 'EW-P1/Rail ' + id } : {};
                const leaf = g.add('ew-p1-leaf-0' + id + suffix, 2, 'switch', attrs);
                g.link(leaf, upper, id === 7 ? 'yes' : 'no');
            }
            const { model, lay, facets } = g.draw();
            const view = T.view(lay, facets, 'planes', '7', true);
            assert.deepEqual(facets.rails, ['7', '8']);
            assert.equal(view.nodes.length, 2);
            assert.equal(view.edges.length, 1);
            assert.deepEqual(V.stops(model, view).map(stop => stop.state), ['missing']);
        }
    }
});

test('hiding endpoints preserves inferred rail levels and upstream faults', () => {
    const g = graph();
    const core = g.add('ew-p1-sspine-01', 1);
    const spines = [1, 2].map((id) => g.add('ew-p1-spine-' + id, 1));
    spines.forEach((spine, i) => g.link(core, spine, i === 0 ? 'yes' : 'no'));
    for (const id of [1, 2]) {
        const leaf = g.add('ew-p1-leaf-' + id, 1);
        for (const spine of spines) g.link(spine, leaf);
        g.link(leaf, g.add('gpu-' + id, 1, 'server'));
    }
    const { model, facets } = g.draw();
    for (const inferLayers of [true, false]) {
        const view = (showEndpoints) => T.view(V.layout({ ...model, inferLayers }, { showEndpoints }), facets, 'planes', '1', true);
        const all = view(true), hidden = view(false);
        assert.deepEqual(hidden.nodes, all.nodes.filter((n) => !n.endpoint));
        assert.ok(hidden.at.has(core));
        assert.deepEqual(V.stops(model, hidden).map((stop) => stop.state), ['missing']);
    }
});

test('one visible GPU cannot move a core fault between rails', () => {
    const g = graph();
    const core = g.add('ew-p1-core-1', 1);
    for (const id of [1, 2]) {
        const leaf = g.add('ew-p1-leaf-' + id, 1);
        const spine = g.add('ew-p1-spine-' + id, 1);
        g.link(leaf, spine);
        g.link(spine, core, id === 2 ? 'yes' : 'no');
        if (id === 1) g.link(leaf, g.add('gpu-1', 1, 'server'));
    }
    const { model, facets } = g.draw();
    for (const inferLayers of [true, false]) {
        const lay = V.layout({ ...model, inferLayers });
        const faults = rail => V.stops(model, T.view(lay, facets, 'planes', rail, true));
        assert.deepEqual(faults('1'), []);
        assert.deepEqual(faults('2').map(stop => stop.state), ['missing']);
    }
});

test('a dense plane without GPUs keeps the shared core above both rails', () => {
    const g = graph();
    const core = g.add('ew-p1-core-1', 1);
    const spines = [1, 2].map(id => g.add('ew-p1-spine-' + id, 1));
    spines.forEach((s, i) => g.link(s, core, i === 0 ? 'yes' : 'no'));
    for (const id of [1, 2]) {
        const leaf = g.add('ew-p1-leaf-' + id, 1);
        for (const spine of spines) g.link(leaf, spine);
    }
    const { model, facets } = g.draw();
    for (const inferLayers of [true, false]) {
        const lay = V.layout({ ...model, inferLayers });
        for (const id of ['1', '2']) {
            const view = T.view(lay, facets, 'planes', id, true);
            const tier = name => view.nodes[view.at.get(name)].tier;
            assert.deepEqual(names(view), [core, 'ew-p1-leaf-' + id, ...spines]);
            assert.ok(tier(core) < tier(spines[0]) && tier(spines[0]) < tier('ew-p1-leaf-' + id));
            assert.deepEqual(V.stops(model, view).map(stop => stop.state), ['missing']);
        }
    }
});

test('a split fabric keeps endpoints and faults in the right pod', () => {
    const g = graph();
    for (const [site, tier] of [['sea', 1], ['ist', 11]]) {
        const extra = { group: 'Frontend/' + site };
        g.add(site + '-leaf', tier + 1, 'switch', extra);
        g.link(site + '-leaf', g.add(site + '-spine', tier, 'switch', extra));
        g.link(site + '-leaf', g.add(site + '-fw', 20, 'firewall', extra));
    }
    g.add('ist-fw2', 20, 'firewall', { group: 'Frontend/ist' });
    g.link('ist-leaf', 'ist-fw2');
    g.link('ist-fw', 'ist-fw2', 'yes');
    for (const shared of [false, true]) {
        if (shared) g.link('sea-leaf', 'ist-fw2');
        const { lay, facets, model } = g.draw();
        const sea = T.view(lay, facets, 'block:sea', '', true);
        const ist = T.view(lay, facets, 'block:ist', '', true);
        assert.deepEqual(names(sea), [...(shared ? ['ist-fw2'] : []), 'sea-fw', 'sea-leaf', 'sea-spine']);
        assert.deepEqual(names(ist), ['ist-fw', 'ist-fw2', 'ist-leaf', 'ist-spine']);
        assert.equal(V.stops(model, sea).length, 0);
        assert.equal(V.stops(model, ist).length, 1);
    }
});

test('a fabric of explicit endpoints remains selectable even when they hang below a different fabric', () => {
    for (const attached of [false, true]) {
        const g = graph();
        g.add('leaf-1', 1, 'switch', { group: 'EW-P1' });
        for (const name of ['fw-1', 'fw-2']) {
            g.add(name, 2, 'firewall', { group: 'DMZ', managed: true, matched: true });
            if (attached) g.link('leaf-1', name);
        }
        g.link('fw-1', 'fw-2', 'yes');
        const { lay, facets, model } = g.draw();
        const view = T.view(lay, facets, 'block:DMZ', '', true);
        assert.deepEqual(names(view), ['fw-1', 'fw-2']);
        assert.deepEqual(V.stops(model, view).map((stop) => stop.state), ['missing']);
        assert.equal(T.view(lay, facets, 'block:EW-P1', '', true).nodes.length, attached ? 3 : 1);
        assert.equal(T.view(lay, facets, 'block:DMZ', '1', true).nodes.length, 0);
        const hidden = g.draw({ showEndpoints: false });
        assert.equal(T.view(hidden.lay, hidden.facets, 'block:DMZ', '', true).nodes.length, 0);
    }
});

test('shared labels count the visible hosts, with no stale mark on a hostless rail', () => {
    const { lay, facets } = planes();
    assert.deepEqual(lay.marks.map((m) => m.count), [3]);
    for (const [rail, counts] of [['1', [2]], ['2', [1]], ['10', []]]) {
        const filtered = T.view(lay, facets, 'planes', rail, true);
        assert.deepEqual(filtered.marks.map((m) => m.count), counts);
    }
    assert.deepEqual(lay.marks.map((m) => m.count), [3], 'filtering cannot mutate the source mark');
    const hidden = planes({ showEndpoints: false });
    assert.deepEqual(T.view(hidden.lay, hidden.facets, 'planes', '2', true).marks, []);
});

// Two planes of one spine and two rails, and whatever cables a test adds.
function crossed(...cables) {
    const g = graph();
    for (const plane of [1, 2]) {
        const spine = g.add('ew-p' + plane + '-spine-01', 1);
        for (const rail of [1, 2]) g.link(spine, g.add('ew-p' + plane + '-leaf-' + rail, 2));
    }
    g.add('ew-p2-leaf-3', 2, 'switch', { unreachable: true });
    g.link('ew-p2-spine-01', 'ew-p2-leaf-3');
    g.link('ew-p1-leaf-2', g.add('gpu', 8, 'server'));
    cables.forEach((cable) => g.link(...cable));
    return g;
}

test('a bad cable between two fabrics is in the view of either one, with a guest at its far end', () => {
    const { model, lay, facets } = crossed(['ew-p1-leaf-1', 'ew-p2-leaf-3', 'fail'], ['ew-p2-leaf-3', 'ew-p2-leaf-3', 'fail']).draw();
    const plain = crossed().draw(), key = 'ew-p1-leaf-1\u0000ew-p2-leaf-3';
    const own = T.view(plain.lay, plain.facets, 'block:EW-P1', '', true);
    const one = T.view(lay, facets, 'block:EW-P1', '', true);
    const guest = one.nodes.filter((n) => n.guest), edge = one.edges.find((e) => e.key === key);
    assert.deepEqual(guest.map((n) => n.name), ['ew-p2-leaf-3']);
    assert.deepEqual([one.nodes[edge.a].name, one.nodes[edge.b].name, edge.problem, edge.connected].sort(), ['ew-p1-leaf-1', 'ew-p2-leaf-3', false, true].sort());
    assert.ok(!lay.nodes.some((n) => n.guest), 'the full drawing is not touched');
    // Its place does not stretch the window, and what else is wrong with it belongs to its own fabric.
    assert.deepEqual(one.box, own.box);
    const stops = V.stops(model, one, true);
    assert.deepEqual(stops.map((s) => [s.type, s.state, !!s.unreachable, s.selfCount || 0]), [['edge', 'unexpected', false, 0]]);
    assert.equal(trace(model, one, 'ew-p1-leaf-1', 'ew-p2-leaf-3').result, null, 'nor is it a way on');
    const other = T.view(lay, facets, 'block:EW-P2', '', true);
    assert.deepEqual(other.nodes.filter((n) => n.guest).map((n) => n.name), ['ew-p1-leaf-1']);
    // A rail shows the bad cables of its own leaves, a view without LLDP shows none.
    assert.ok(T.view(lay, facets, 'block:EW-P1', '1', true).edges.some((e) => e.key === key));
    assert.ok(!T.view(lay, facets, 'block:EW-P1', '2', true).edges.some((e) => e.key === key));
    assert.ok(!T.view(lay, facets, 'block:EW-P1', '', false).nodes.some((n) => n.guest));
    // A planned, healthy cable to another fabric brings nobody along.
    const healthy = crossed(['ew-p1-leaf-1', 'ew-p2-leaf-1']).draw();
    assert.ok(!T.view(healthy.lay, healthy.facets, 'block:EW-P1', '', true).nodes.some((n) => n.guest));
});

test('the problems a view leaves out are counted as the tour counts them', () => {
    const { model, lay, facets } = crossed(['ew-p1-leaf-1', 'ew-p2-leaf-3', 'fail'], ['ew-p1-leaf-1', 'ew-p1-spine-01', 'yes'],
        ['ew-p1-leaf-2', 'gpu', 'yes']).draw();
    const all = (reach = true, lldp = true) => V.stops(model, T.view(lay, facets, '', '', lldp), reach).length;
    const out = (scope, rail = '', { reach = true, lldp = true, from = lay } = {}) => T.elsewhere(model, T.view(from, facets, scope, rail, lldp), lldp, reach);
    // ew-p1-leaf-1 with two bad cables, ew-p2-leaf-3 that was not reached, and the cable of the server.
    assert.equal(all(), 3);
    assert.equal(out(''), 0);
    assert.equal(out('block:EW-P1'), 1);
    assert.equal(out('block:EW-P2'), 2, 'leaf-1 is one problem, and one of its cables is not in this view');
    assert.equal(out('block:EW-P1', '2'), 2);
    assert.equal(out('block:EW-P2', '', { lldp: false }), 0);
    assert.equal(out('block:EW-P1', '', { lldp: false }), 1);
    assert.equal(out('block:EW-P1', '', { reach: false }), 0);
    assert.equal(out('', '', { from: V.layout(model, { showEndpoints: false }) }), 1, 'the server is not drawn');
});

test('stale selections and empty input return a finite, empty view', () => {
    for (const { lay, facets } of [planes(), graph().draw()]) {
        const empty = T.view(lay, facets, 'block:EW-P2', '10', true);
        assert.deepEqual(empty.nodes, []);
        assert.deepEqual(empty.edges, []);
        assert.equal(empty.at.size, 0);
        assert.equal(empty.active.size, 0);
        assert.ok([...empty.box.min, ...empty.box.max].every(Number.isFinite));
        assert.deepEqual(T.rails(empty, facets, 'planes'), []);
    }
});

test('turning off LLDP findings retains cable state, topology and independent reachability stops', () => {
    const g = graph();
    g.add('a', 1, 'switch', { unreachable: true });
    g.add('b', 2);
    g.link('a', 'b', 'yes');
    const { model, lay, facets } = g.draw(), hidden = T.view(lay, facets, '', '', false);
    assert.equal(hidden.edges[0].problem, false);
    assert.equal(hidden.edges[0].state, 'missing');
    assert.equal(hidden.edges[0].connected, false);
    assert.equal(lay.edges[0].problem, true);
    assert.deepEqual(V.stops(model, hidden).map((s) => s.unreachable), [true]);
    assert.equal(V.stops(model, hidden, false).length, 0);
    assert.deepEqual(V.stops(model, lay, false).map((s) => s.type), ['edge']);
});

test('trace and hops retain both equal paths and orient each branch in either direction', () => {
    const g = graph();
    g.add('z', 2); g.add('a', 2);
    g.add('m1', 1, 'switch', { unreachable: true }); g.add('m2', 1);
    g.link('z', 'm1'); g.link('a', 'm1'); g.link('m2', 'z'); g.link('m2', 'a');
    const { model, lay } = g.draw();
    for (const [from, to] of [['z', 'a'], ['a', 'z']]) {
        const { before, result } = trace(model, lay, from, to, { verified: true });
        assert.deepEqual([before.hops, result.count], [2, 2]);
        const rows = T.hops(lay, result);
        assert.deepEqual(rows.map((row) => row.length), [2, 2]);
        assert.deepEqual(rows[0].map((r) => r.to).sort(), ['m1', 'm2']);
        assert.deepEqual(rows[1].map((r) => r.from).sort(), ['m1', 'm2']);
        assert.ok(rows[0].every((r) => r.from === from) && rows[1].every((r) => r.to === to));
        rows.flat().forEach(({ id, from, to }) => {
            const e = lay.edges[id];
            assert.deepEqual([lay.nodes[e.a].name, lay.nodes[e.b].name].sort(), [from, to].sort());
        });
        for (const omit of [{ node: 'm2' }, { edge: lay.edges[rows[0].find((r) => r.to === 'm2').id].key }]) {
            const rerouted = trace(model, lay, from, to, { omit });
            assert.equal(rerouted.before.count, 2);
            assert.equal(rerouted.result.count, 1);
            assert.deepEqual(rerouted.result.byHop[1], [lay.at.get('m1')]);
        }
        assert.equal(trace(model, lay, from, to, { omit: { node: to } }).result, null);
        assert.equal(trace(model, lay, from, to).result.count, 2);
    }
    assert.ok(lay.edges.every((e) => e.connected));
    assert.equal(trace(model, lay, 'a', 'a').result, null);
    assert.equal(T.trace(model, lay, -1, 0).result, null);
});

test('packet flow rotates each plane independently, with natural leaf order in either direction', () => {
    const g = graph(), a = g.add('gpu-a', 8, 'server'), b = g.add('gpu-b', 8, 'server');
    for (const name of ['ew-p2-leaf-2', 'ew-p1-leaf-10', 'ew-p1-leaf-2']) {
        g.link(g.add(name, 2), a);
        g.link(b, name);
    }
    const { model, lay, facets } = g.draw();
    const leaves = (rows) => rows[0].map((s) => lay.nodes[s.to].name);
    for (const [src, dst] of [[a, b], [b, a]]) {
        const plan = T.flowPlan(lay, facets, trace(model, lay, src, dst).result);
        assert.deepEqual(leaves(T.flowSteps(plan, 'plane', 0)), ['ew-p1-leaf-2', 'ew-p2-leaf-2']);
        assert.deepEqual(leaves(T.flowSteps(plan, 'plane', 1)), ['ew-p1-leaf-10', 'ew-p2-leaf-2']);
        const all = T.flowSteps(plan, 'all');
        assert.deepEqual(leaves(all), ['ew-p1-leaf-2', 'ew-p1-leaf-10', 'ew-p2-leaf-2']);
        assert.deepEqual(all[0].map((s) => s.plane), ['EW-P1', 'EW-P1', 'EW-P2']);
        assert.deepEqual(all[1].map((s) => s.plane), ['EW-P1', 'EW-P1', 'EW-P2']);
        for (let cycle = 0; cycle < 6; cycle++) {
            const [[first], [last]] = T.flowSteps(plan, 'sequential', cycle);
            assert.deepEqual(first, all[0][cycle % 3]);
            assert.equal(first.from, lay.at.get(src));
            assert.equal(first.to, last.from);
            assert.equal(last.to, lay.at.get(dst));
        }
    }
});

test('packet flow respects filtered indices, omitted links, neutral fabrics and disconnected endpoints', () => {
    const { model, lay, facets } = planes();
    const plan = (view, omit) => T.flowPlan(view, facets, trace(model, view, 'gpu-a', 'gpu-b', { omit }).result);
    assert.deepEqual(T.flowSteps(plan(lay), 'plane')[0].map((s) => s.plane), ['EW-P1', 'EW-P2', null]);
    const view = T.view(lay, facets, 'planes', '1', true);
    const p2 = T.flowSteps(plan(view, { node: 'ew-p1-leaf-1' }), 'all');
    assert.deepEqual(p2.map((row) => row.length), [1, 1]);
    for (const { id, from, to, plane } of p2.flat()) {
        assert.equal(plane, 'EW-P2');
        assert.deepEqual(new Set([from, to]), new Set([view.edges[id].a, view.edges[id].b]));
    }
    const omitted = plan(view, { edge: view.edges[p2[1][0].id].key });
    assert.deepEqual(T.flowSteps(omitted, 'plane')[0].map((s) => s.plane), ['EW-P1']);
    const single = T.view(lay, facets, 'block:EW-P2', '1', true);
    const none = plan(single, { node: 'ew-p2-leaf-1' });
    assert.equal(none, null);
    assert.deepEqual(T.flowSteps(none, 'plane'), []);
});

test('a shared first hop can lead to many complete routes without enumerating them', () => {
    const g = graph();
    let node = g.add('a', 1);
    g.link(node, g.add('entry', 1));
    node = 'entry';
    for (let i = 0; i < 30; i++) {
        const end = g.add('merge-' + i, 1);
        for (const prefix of ['left-', 'right-']) {
            const mid = g.add(prefix + i, 1);
            g.link(node, mid);
            g.link(mid, end);
        }
        node = end;
    }
    const { model, lay, facets } = g.draw();
    const result = trace(model, lay, 'a', node).result;
    assert.equal(result.count, 2 ** 30);
    const plan = T.flowPlan(lay, facets, result);
    assert.equal(T.flowSteps(plan, 'all').flat().length, 121);
    for (const cycle of [0, 1, 2 ** 29, 2 ** 30 - 1, 2 ** 30]) {
        const path = T.flowSteps(plan, 'plane', cycle);
        assert.equal(path.length, 61);
        for (let i = 0; i < 30; i++) {
            const step = path[2 * i + 1][0];
            assert.equal(step.from, path[2 * i][0].to);
            assert.equal(step.to, path[2 * i + 2][0].from);
            assert.equal(lay.nodes[step.to].name, (cycle & (1 << (29 - i)) ? 'right-' : 'left-') + i);
        }
    }
});

test('verified paths require one confirmed cable per hop and omitting a pair removes every parallel cable', () => {
    const g = graph();
    for (const name of ['a', 'b', 'c', 'd']) g.add(name, 1);
    g.link('a', 'b', 'yes'); g.link('b', 'a');
    g.link('a', 'c', 'no_lldp'); g.link('b', 'c'); g.link('d', 'a', 'fail');
    const { model, lay } = g.draw();
    const pair = lay.edges.find((e) => e.cables === 2);
    assert.equal(pair.state, 'missing');
    assert.equal(trace(model, lay, 'a', 'c').result.hops, 1);
    const filtered = trace(model, lay, 'a', 'c', { verified: true, omit: { edge: pair.key } });
    assert.deepEqual([filtered.before.count, filtered.before.hops], [1, 2]);
    assert.equal(filtered.result, null);
    assert.equal(trace(model, lay, 'd', 'a').result.hops, 1);
    assert.equal(trace(model, lay, 'd', 'a', { verified: true }).result, null);
    assert.equal(trace(model, lay, 'a', 'b', { omit: { edge: pair.key } }).result.hops, 2);
    assert.equal(trace(model, lay, 'a', 'b', { verified: true }).result.hops, 1);
});

test('transit policy may exclude a firewall but still lets it start or end a path', () => {
    const g = graph();
    g.add('leaf-a', 1); g.add('leaf-b', 1);
    for (const icon of ['firewall', 'server', 'host']) {
        g.add(icon, 2, icon); g.link(icon, 'leaf-a'); g.link('leaf-b', icon);
    }
    const { model, lay } = g.draw();
    const open = trace(model, lay, 'leaf-a', 'leaf-b').result;
    assert.deepEqual(open.byHop[1], [lay.at.get('firewall')]);
    assert.equal(trace(model, lay, 'leaf-a', 'leaf-b', { transit: false }).result, null);
    assert.equal(trace(model, lay, 'firewall', 'leaf-a', { transit: false }).result.hops, 1);
    assert.equal(trace(model, lay, 'leaf-b', 'firewall', { transit: false }).result.hops, 1);
});

test('disabling firewall transit leaves both unknown WAN devices available in Networks', () => {
    const model = L.buildModel(V.example('networks')), lay = V.layout(model);
    const routes = (transit) => trace(model, lay, 'dc1-a-sw-ftb1', 'dc1-a-sw-ftb2', { transit }).result;
    assert.equal(routes(true).count, 16);
    const filtered = routes(false);
    assert.equal(filtered.count, 14);
    const icons = filtered.byHop[1].map((i) => model.nodes.get(lay.nodes[i].name).icon);
    assert.equal(icons.filter((icon) => icon === 'unknown').length, 2);
    assert.ok(!icons.includes('firewall'));
});

test('routing handoff carries strict IPv4 and optional VRFs in the fragment only', () => {
    const pair = { src: '10.0.0.1', dst: '192.0.2.255' };
    const base = '/tracepath.html#src=10.0.0.1&dst=192.0.2.255';
    assert.equal(T.routingURL(pair), base);
    assert.equal(T.routingURL({ ...pair, srcVrf: '', dstVrf: 'infra' }), base + '&dstVrf=infra');
    assert.equal(T.routingURL({ ...pair, srcVrf: 'blue-1', dstVrf: 'DC_2.vrf' }), base + '&srcVrf=blue-1&dstVrf=DC_2.vrf');
    assert.equal(T.routingURL({ ...pair, srcVrf: 'a'.repeat(64) }), base + '&srcVrf=' + 'a'.repeat(64));
    for (const field of ['src', 'dst']) {
        for (const value of ['', '10.0.1', '10.0.0.01', '10.0.0.256', '::1', ' 10.0.0.1', '10.0.0.1?x', undefined, null, 123]) {
            assert.equal(T.routingURL({ ...pair, [field]: value }), '', field + ' ' + value);
        }
    }
    for (const field of ['srcVrf', 'dstVrf']) {
        for (const value of ['x'.repeat(65), 'blue&dst=10.0.0.1', 'vrf/red', 'bad value', '#x', true]) {
            assert.equal(T.routingURL({ ...pair, [field]: value }), '', field + ' ' + value);
        }
    }
});

test('numbered FQDN leaves retain their rail IDs and hidden rail pods have no label', () => {
    const g = graph();
    const spine = g.add('ew-p1-spine-01.dc1', 1);
    for (const id of ['03', '08']) g.link(spine, g.add('ew-p1-leaf-' + id + '.dc1', 2));
    assert.deepEqual(g.draw().facets.rails, ['3', '8']);
    const grouped = graph();
    const core = grouped.add('spine', 1, 'switch', { group: 'EW-P1' });
    for (const id of [1, 2]) grouped.link(core, grouped.add('leaf-' + id, 2, 'switch', { group: 'EW-P1/Rail ' + id }));
    const { lay, facets } = grouped.draw();
    assert.equal(lay.blocks[0].pods.length, 2);
    assert.deepEqual(T.view(lay, facets, '', '2', true).blocks[0].pods.map((p) => p.label), ['Rail 2']);
    assert.equal(lay.blocks[0].pods.length, 2);
});

test('unreachable switches keep their rail and alert when endpoints are hidden, including old snapshots', () => {
    for (const icon of ['unknown', 'switch']) {
        const g = graph();
        const leaf = g.add('ew-p1-leaf-01', 2, icon, { managed: true, matched: true, unreachable: true });
        g.link(g.add('ew-p1-spine-01', 1), leaf);
        g.link(leaf, g.add('gpu-01', 3, 'server'));
        const { model, lay, facets } = g.draw({ showEndpoints: false });
        const view = T.view(lay, facets, 'block:EW-P1', '1', false);
        assert.deepEqual(names(view), [leaf, 'ew-p1-spine-01']);
        assert.deepEqual(V.stops(model, view, true).map((s) => view.nodes[s.at].name), [leaf]);
    }
});
