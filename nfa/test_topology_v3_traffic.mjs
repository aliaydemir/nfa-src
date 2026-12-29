import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import vm from 'node:vm';

const require = createRequire(import.meta.url);
const { buildModel } = require('../html/topology/v2-layout.js');
const { measurements } = require('../html/topology/v3-traffic.js');
const source = readFileSync(new URL('../html/topology/v3-traffic.js', import.meta.url), 'utf8');
const modelOf = (...links) => buildModel({
    nodes: [{ name: 'leaf' }, { name: 'spine' }, { name: 'gpu', icon: 'server' }],
    links: links.map((link, i) => ({
        srcDevice: 'leaf', srcIfName: 'swp' + i, srcPortSpeed: '400Gbps',
        tgtDevice: 'spine', tgtIfName: 'swp' + i, tgtPortSpeed: '400Gbps',
        is_missing: 'no', ...link,
    })),
});
const sample = (host, port, bps) => ({
    metric: { net_host_name: host, interface: port }, value: [1800000000, String(bps)],
});
const browser = (fetch) => {
    const self = {};
    vm.runInNewContext(source, { self, fetch });
    return self.TopologyV3Traffic;
};

test('a bundle shows the busiest measured percentage without summing cable ends', () => {
    const model = modelOf({}, { srcPortSpeed: '100Gbps', tgtPortSpeed: '100Gbps' });
    const [edge] = model.edges.values();
    const rates = measurements(model, [
        sample('leaf', 'swp0', 200e9), sample('spine', 'swp0', 200e9),
        sample('leaf', 'swp1', 70e9), sample('SPINE', 'swp1', 80e9),
    ]);
    assert.deepEqual(rates.get(edge.key), {
        node: 'spine', port: 'swp1', pct: 80, bps: 80e9, speedBps: 100e9,
    });
    assert.equal(edge.state, 'ok');
});

test('one switch end suffices, including an observed zero', () => {
    const model = modelOf({ srcPortSpeed: '100Mbps', tgtDevice: 'gpu', tgtPortSpeed: 'N/A' });
    const [edge] = model.edges.values();
    assert.equal(measurements(model, [sample('leaf', 'swp0', 25e6)]).get(edge.key).pct, 25);
    assert.equal(measurements(model, [sample('leaf', 'swp0', 0)]).get(edge.key).pct, 0);
});

test('absent or invalid samples and unknown speed are never shown as idle', () => {
    const model = modelOf({ srcPortSpeed: 'N/A' });
    const invalid = ['', ' ', 'NaN', 'Inf', -1, null, false].map(v => sample('spine', 'swp0', v));
    assert.equal(measurements(model, [
        ...invalid, null, {}, sample('leaf', 'swp0', 1e9), sample('spine', 'swp9', 10e9),
    ]).size, 0);
    for (const speed of ['0Gbps', '100', undefined, 'unknown']) {
        assert.equal(measurements(modelOf({ srcPortSpeed: speed }), [sample('leaf', 'swp0', 1)]).size, 0);
    }
});

test('traffic follows the observed cable if a port is wired to an unexpected peer', () => {
    const model = modelOf(
        { is_missing: 'yes' }, { is_missing: 'fail', srcIfName: 'swp0', tgtDevice: 'gpu' },
        { is_missing: 'no_lldp' }, { srcPortStatus: 'DOWN' },
    );
    const rates = measurements(model, [0, 2, 3].map(i => sample('leaf', 'swp' + i, 1e9)));
    assert.equal(rates.size, 1);
    const [expected, observed] = model.edges.values();
    assert(!rates.has(expected.key));
    assert(rates.has(observed.key));
    assert.equal(observed.state, 'unexpected');
});

test('traffic loads on demand using one fixed local query for every cable', async () => {
    const calls = [];
    const traffic = browser(async (url, opts) => {
        calls.push({ url, opts });
        return { ok: true, json: async () => ({ success: true, data: { result: [sample('leaf', 'swp0', 4e9)] } }) };
    });
    assert.equal(calls.length, 0);
    const model = modelOf({}, { srcIfName: 'from-device' }, { tgtDevice: 'gpu' });
    const rates = await traffic.load(model);
    assert.equal(rates.size, 1);
    assert.equal([...rates.values()][0].pct, 1);
    assert.equal(calls.length, 1);
    const [{ url, opts }] = calls;
    assert.equal(url, '/fabric-api.sh?action=prometheus-query');
    assert.equal(opts.method, 'POST');
    assert.equal(opts.credentials, 'same-origin');
    assert.equal(opts.mode, 'same-origin');
    assert.equal(opts.redirect, 'error');
    const { query } = JSON.parse(opts.body);
    // Cumulus 5.15 and 5.16 do not send if_in_octets, only ether_stats_octets with the same count.
    for (const counter of ['if_in_octets', 'ether_stats_octets', 'if_out_octets']) {
        const name = 'cumulus_nvswitch_interface_' + counter;
        assert(query.includes('rate(' + name + '[5m])'));
        assert(query.includes('time() - timestamp(' + name + ') <= 120'));
    }
    assert(query.includes('max by (net_host_name, interface)'));
    assert(query.endsWith('* 8'));
    assert(!query.includes('from-device'));
});

test('stale or malformed results never color a pair even if the proxy replied successfully', async () => {
    const now = 1800000000;
    const model = modelOf({ srcPortSpeed: '100 Gbps' }, { srcPortStatus: 'down' });
    const [edge] = model.edges.values();
    const rates = async (stamp) => {
        const row = sample('leaf', 'swp0', 35e9);
        row.value[0] = stamp;
        const traffic = browser(async () => ({
            ok: true, headers: new Headers({ Date: new Date(now * 1000).toUTCString() }),
            json: async () => ({ success: true, data: { result: [row, sample('leaf', 'swp1', 400e9)] } }),
        }));
        return traffic.load(model);
    };
    assert.equal((await rates(now - 120)).get(edge.key).pct, 35);
    for (const stamp of [now - 121, now + 121, null, '', true, Infinity, NaN]) {
        assert.equal((await rates(stamp)).size, 0);
    }
});

test('missing telemetry, expired sessions and cancellation yield no measurements, and say which it was', async () => {
    const model = modelOf({});
    const answers = (body) => async () => ({ ok: true, json: async () => body });
    for (const [fetch, why] of [
        [async () => { throw Error('offline'); }, 'no answer'],
        [async () => ({ ok: false, status: 401 }), 'signed out'],
        [async () => ({ ok: false, status: 502 }), 'HTTP 502'],
        [async () => ({ ok: true, json: async () => { throw Error('sign-in page'); } }), 'no answer'],
        [answers({ success: false }), 'unexpected answer'],
        [answers({ success: false, error: 'Connection error: refused' }), 'Connection error: refused'],
        [answers({ success: true, data: { result: {} } }), 'unexpected answer'],
        // Asked and answered: nothing was measured.
        [answers({ success: true, data: { result: [] } }), undefined],
    ]) {
        const read = await browser(fetch).load(model);
        assert.deepEqual([read.size, read.failed], [0, why]);
    }
    let count = 0;
    const traffic = browser(() => { count++; });
    assert.equal((await traffic.load(model, AbortSignal.abort())).size, 0);
    assert.equal((await traffic.load(modelOf())).size, 0);
    assert.equal(count, 0);
});

test('a port attributed to conflicting peers does not supply two traffic measurements', () => {
    const model = modelOf({}, { is_missing: 'fail', srcIfName: 'swp0', tgtDevice: 'gpu' });
    const ambiguous = sample('leaf', 'swp0', 200e9);
    assert.equal(measurements(model, [ambiguous]).size, 0);
    const rates = measurements(model, [ambiguous, sample('gpu', 'swp1', 80e9)]);
    assert.equal(rates.size, 1);
    assert.equal([...rates.values()][0].pct, 20);
});

test('a contradicted unexpected neighbour stays visible but cannot relay or take the real port rate', () => {
    const model = modelOf({}, { is_missing: 'fail', conflict: true, srcIfName: 'swp0', tgtDevice: 'gpu' });
    const V = require('../html/topology/v3-layout.js');
    const view = V.layout(model);
    const stale = view.edges.find((e) => e.state === 'unexpected');
    assert.equal(stale.problem, true);
    assert.equal(stale.connected, false);
    assert.equal(V.paths(model, view, view.at.get('spine'), view.at.get('gpu')), null);
    const rates = measurements(model, [sample('leaf', 'swp0', 80e9)]);
    assert.deepEqual([...rates.values()].map((x) => x.pct), [20]);
});

test('a 2 Gbps sample on a 2500 Mbps port is 80 percent', () => {
    const model = modelOf({ srcPortSpeed: '2500Mbps' });
    const rates = measurements(model, [sample('leaf', 'swp0', 2e9)]);
    assert.equal([...rates.values()][0].pct, 80);
});
