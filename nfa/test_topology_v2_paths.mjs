// Exercise the page's path selection with the same graph used for v3.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';

const require = createRequire(import.meta.url);
const L = require('../html/topology/v2-layout.js');
const V = require('../html/topology/v3-layout.js');
const page = readFileSync(new URL('../html/topology/v2.html', import.meta.url), 'utf8');
const section = (first, next) => page.slice(page.indexOf(first), page.indexOf(next, page.indexOf(first)));
const paths = section('const shown =', 'const problemCount =') + section('const tracePaths =', 'const renderFocus =');
const device = (name, icon = 'switch') => ({ name, icon });
const link = (srcDevice, tgtDevice, extra = {}) => ({ srcDevice, tgtDevice, is_missing: 'no', ...extra });

function compare(data, from, to, expected, endpoints = true) {
    const model = L.buildModel(data);
    const S = { ...model, prefs: { endpoints } };
    const v2 = vm.runInNewContext(paths + '\nbuildGraph(); tracePaths', { S })(from, to);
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
    const S = { ...model, prefs: { endpoints: true }, nodeEls: new Map([[name, {}]]), edgeEls: new Map() };
    const api = vm.runInNewContext(section('const shown =', '// ---------- layout') +
        section('const visibleLinkCounts =', 'const renderLegend =') +
        '\nbuildGraph(); ({problemCount, worstState, visibleLinkCounts})', { S, STATE_RANK: L.STATE_RANK });
    assert.deepEqual(model.nodes.get(name).selfLinks, [{ ports: ['swp1', 'swp2'], state: 'unexpected' }]);
    assert.equal(api.problemCount(name), 1);
    assert.equal(api.worstState(name), 'unexpected');
    assert.equal(api.visibleLinkCounts().unexpected, 1);
    assert.deepEqual(S.adj.get(name).length, 0);
    const lay = V.layout(model);
    assert.equal(lay.edges.length, 0);
    const [stop] = V.stops(model, lay);
    assert.deepEqual([stop.type, stop.state, lay.nodes[stop.i].name, stop.edges], ['node', 'unexpected', name, []]);
    assert.equal(V.paths(model, lay, 0, 0), null);
});

test('a planned same-device cable missing in both directions is one local problem and never a route', () => {
    const name = 'leaf-a', pair = (srcIfName, tgtIfName) => link(name, name, { srcIfName, tgtIfName, is_missing: 'yes' });
    const model = L.buildModel({ nodes: [device(name)], links: [pair('swp2', 'swp1'), pair('swp1', 'swp2')] });
    const S = { ...model, prefs: { endpoints: true }, nodeEls: new Map([[name, {}]]), edgeEls: new Map() };
    const api = vm.runInNewContext(section('const shown =', '// ---------- layout') +
        section('const visibleLinkCounts =', 'const renderLegend =') +
        '\nbuildGraph(); ({problemCount, worstState, visibleLinkCounts})', { S, STATE_RANK: L.STATE_RANK });
    assert.equal(api.problemCount(name), 1);
    assert.equal(api.worstState(name), 'missing');
    assert.equal(api.visibleLinkCounts().missing, 1);
    assert.equal(api.visibleLinkCounts().unexpected, 0);
    assert.equal(S.adj.get(name).length, 0);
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
        const S = { ...model, prefs: { endpoints: true }, nodeEls: new Map([[name, {}]]), edgeEls: new Map() };
        const api = vm.runInNewContext(section('const shown =', '// ---------- layout') +
            section('const visibleLinkCounts =', 'const renderLegend =') +
            '\nbuildGraph(); ({problemCount, worstState, visibleLinkCounts})', { S, STATE_RANK: L.STATE_RANK });
        assert.equal(model.nodes.get(name).selfLinks.length, 1);
        assert.equal(api.visibleLinkCounts()[expected], 1);
        assert.equal(api.problemCount(name), expected === 'ok' ? 0 : 1);
        assert.equal(api.worstState(name), expected);
        const lay = V.layout(model);
        assert.equal(lay.edges.length, 0);
        assert.equal(S.adj.get(name).length, 0);
        assert.deepEqual(V.stops(model, lay).map((s) => s.state), expected === 'ok' ? [] : ['nolldp']);
        assert.equal(V.stops(model, { ...lay, lldp: false }).length, 0);
    }
});

test('v2 ignores a late older response and warns on failed refreshes until the next valid snapshot', async () => {
    const pending = [], S = { prefs: { endpoints: true } };
    const warning = { hidden: true };
    const load = vm.runInNewContext(section('const buildModel =', '// ---------- layout') +
        section('const load = async', '// ---------- events') + '\nload', {
        S, L, render() {}, fetch: () => new Promise((resolve) => pending.push(resolve)),
        $: () => warning,
    });
    const response = (data) => ({ ok: true, text: async () => JSON.stringify(data) });
    const snapshot = (is_missing) => response({
        nodes: [device('leaf'), device('spine')], links: [link('leaf', 'spine', { is_missing })],
    });
    const slow = load(), fast = load();
    pending.pop()(snapshot('yes'));
    await fast;
    pending.pop()(snapshot('no'));
    await slow;
    assert.equal([...S.edges.values()][0].state, 'missing');
    const original = S.data;
    for (const bad of [{ ok: false, status: 502 }, response({ status: 'unavailable' }), response({ nodes: [{}], links: [] })]) {
        const attempt = load();
        pending.pop()(bad);
        await attempt;
        assert.equal(S.data, original);
        assert.equal(warning.hidden, false);
        const recovery = load();
        pending.pop()(snapshot('yes'));
        await recovery;
        assert.equal(warning.hidden, true);
    }
    const lateFailure = load(), newer = load();
    pending.pop()(snapshot('no'));
    await newer;
    pending.pop()({ ok: false, status: 502 });
    await lateFailure;
    assert.equal(warning.hidden, true);
    assert.equal([...S.edges.values()][0].state, 'ok');
});
