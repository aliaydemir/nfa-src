// Exercise the page's path selection with the same graph used for v3.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const C = require('../html/topology/v2-scene.js');
const V = require('../html/topology/v3-layout.js');
const device = (name, icon = 'switch') => ({ name, icon });
const link = (srcDevice, tgtDevice, extra = {}) => ({ srcDevice, tgtDevice, is_missing: 'no', ...extra });

function compare(data, from, to, expected, endpoints = true) {
    const model = L.buildModel(data);
    const adj = C.graph(model, (name) => endpoints || !model.nodes.get(name).endpoint);
    const v2 = C.tracePaths(model.nodes, adj, from, to);
    const lay = V.layout(model, { showEndpoints: endpoints });
    const v3 = V.paths(model, lay, lay.at.get(from), lay.at.get(to));
    for (const path of [v2, v3]) assert.deepEqual(path && [path.hops, path.count], expected);
    return v2;
}

test('shared hosts cannot join two planes or displace a longer valid route', () => {
    for (const icon of ['server', 'host']) {
        const data = {
            nodes: [device('ew-p1-leaf-01'), device('ew-p2-leaf-01'), device('gpu', icon)],
            links: [link('ew-p1-leaf-01', 'gpu'), link('gpu', 'ew-p2-leaf-01')],
        };
        compare(data, 'ew-p1-leaf-01', 'ew-p2-leaf-01', null);
        compare(data, 'gpu', 'ew-p1-leaf-01', [1, 1]);
        compare(data, 'ew-p1-leaf-01', 'gpu', [1, 1]);
        compare(data, 'gpu', 'ew-p1-leaf-01', null, false);
        data.nodes.push(device('sw'), device('fw', 'firewall'));
        data.links.push(link('ew-p1-leaf-01', 'sw'), link('sw', 'fw'), link('fw', 'ew-p2-leaf-01'));
        const route = compare(data, 'ew-p1-leaf-01', 'ew-p2-leaf-01', [3, 1]);
        assert.deepEqual([...route.sample], ['ew-p1-leaf-01', 'sw', 'fw', 'ew-p2-leaf-01']);
        compare(data, 'ew-p1-leaf-01', 'ew-p2-leaf-01', null, false);
    }
});

test('one surviving cable connects the pair, a DOWN or contradicted unexpected cable cannot', () => {
    for (const bad of [{ is_missing: 'yes' }, { tgtPortStatus: 'DOWN' },
        { is_missing: 'fail', srcPortStatus: 'DOWN' }, { is_missing: 'fail', conflict: true }]) {
        const data = { nodes: [device('leaf'), device('spine')], links: [link('leaf', 'spine', bad)] };
        compare(data, 'leaf', 'spine', null);
        data.links.push(link('spine', 'leaf'));
        compare(data, 'leaf', 'spine', [1, 1]);
    }
});

test('a same-device LLDP failure is counted once on the device and never becomes a route', () => {
    const name = 'leaf-a';
    const loop = (a, b) => link(name, name, { srcIfName: a, tgtIfName: b, is_missing: 'fail' });
    const data = {
        nodes: [device(name)],
        links: [loop('swp2', 'swp1'), loop('swp1', 'swp2'), link(name, name)],
    };
    const model = L.buildModel(data);
    const adj = C.graph(model), wiring = C.wiring(model.nodes, adj, name);
    assert.deepEqual(model.nodes.get(name).selfLinks, [{ ports: ['swp1', 'swp2'], state: 'unexpected' }]);
    assert.equal(wiring.problems, 1);
    assert.equal(wiring.worst, 'unexpected');
    assert.equal(C.counts(model.nodes, adj).unexpected, 1);
    assert.deepEqual(adj.get(name).length, 0);
    const lay = V.layout(model);
    assert.equal(lay.edges.length, 0);
    const [stop] = V.stops(model, lay);
    assert.deepEqual([stop.type, stop.state, lay.nodes[stop.i].name, stop.edges], ['node', 'unexpected', name, []]);
    assert.equal(V.paths(model, lay, 0, 0), null);
});

test('a planned same-device cable missing in both directions is one local problem and never a route', () => {
    const name = 'leaf-a', pair = (srcIfName, tgtIfName) => link(name, name, { srcIfName, tgtIfName, is_missing: 'yes' });
    const model = L.buildModel({ nodes: [device(name)], links: [pair('swp2', 'swp1'), pair('swp1', 'swp2')] });
    const adj = C.graph(model), wiring = C.wiring(model.nodes, adj, name);
    assert.equal(wiring.problems, 1);
    assert.equal(wiring.worst, 'missing');
    assert.equal(C.counts(model.nodes, adj).missing, 1);
    assert.equal(C.counts(model.nodes, adj).unexpected, 0);
    assert.equal(adj.get(name).length, 0);
    const lay = V.layout(model);
    assert.equal(lay.edges.length, 0);
    assert.deepEqual(V.stops(model, lay).map((stop) => [stop.state, stop.selfCount]), [['missing', 1]]);
    assert.equal(V.paths(model, lay, 0, 0), null);
});

test('a verified or silent local cable is counted once and only silence alerts', () => {
    const name = 'leaf-a';
    for (const [a, b, expected] of [['no', 'no', 'ok'], ['no_lldp', 'no_lldp', 'nolldp'], ['no', 'no_lldp', 'nolldp']]) {
        const model = L.buildModel({ nodes: [device(name)], links: [
            link(name, name, { srcIfName: 'swp1', tgtIfName: 'swp2', is_missing: a }),
            link(name, name, { srcIfName: 'swp2', tgtIfName: 'swp1', is_missing: b }),
        ] });
        const adj = C.graph(model), wiring = C.wiring(model.nodes, adj, name);
        assert.equal(model.nodes.get(name).selfLinks.length, 1);
        assert.equal(C.counts(model.nodes, adj)[expected], 1);
        assert.equal(wiring.problems, expected === 'ok' ? 0 : 1);
        assert.equal(wiring.worst, expected === 'ok' ? '' : expected);
        const lay = V.layout(model);
        assert.equal(lay.edges.length, 0);
        assert.equal(adj.get(name).length, 0);
        assert.deepEqual(V.stops(model, lay).map((s) => s.state), expected === 'ok' ? [] : ['nolldp']);
        assert.equal(V.stops(model, { ...lay, lldp: false }).length, 0);
    }
});
