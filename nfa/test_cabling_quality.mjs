import { test } from 'node:test';
import assert from 'node:assert/strict';

// A viewer three hours ahead of UTC: the page shows its times on that clock.
process.env.TZ = 'Europe/Istanbul';
const { default: Quality } = await import('../html/cabling-quality.js');

const ts = Date.parse('2026-12-18T14:00:00Z') / 1000;
const local = { device: 'leaf-01', interface: 'swp3s0' };
const good = { ...local, status: 'excellent', sample_status: 'analyzed', raw_ber: 0,
    effective_ber: 1.5e-254, symbol_error_delta: 0 };
const stable = { ...local, status: 'ok', flaps_1h: 0, flaps_24h: 2 };
const port = q => q.lookup(local.device, local.interface);
const report = (domain, ...rows) => ({
    domain, rows, row_count: rows.length, schema_version: 1,
    collection_status: domain === 'ber' ? 'complete' : 'current', generated_at: ts
});

async function load({ ber = report('ber', good), flap = report('flap', stable),
    manifest = {}, marker = 404, now = ts + 60 } = {}) {
    const files = new Map([
        ['/ber/export_json', ber], ['/flap/export_json', flap],
        ['/monitor-results/.nfa-stale', marker],
        ['/monitor-results/.nfa-current.json', {
            status: 'current', pipeline_complete: true, pipeline_started_at: ts - 60,
            completed_at: '2026-12-18T14:00:30Z', max_age_seconds: 1800,
            skipped: [], ...manifest
        }]
    ]);
    const original = globalThis.fetch, requests = [];
    globalThis.fetch = async (path, options) => {
        requests.push([path, options.cache]);
        const data = files.get(path);
        if (data instanceof Error) throw data;
        const status = typeof data === 'number' ? data : 200;
        return new Response(JSON.stringify(data), { status, headers: { Date: new Date(now * 1000).toUTCString() } });
    };
    try {
        const snapshot = await Quality.load();
        assert.deepEqual(requests.sort(), [...files.keys()].map(path => [path, 'no-store']).sort());
        return snapshot;
    } finally { globalThis.fetch = original; }
}

test('port details preserve zero counters, FEC rates and distinct report timestamps', async () => {
    const q = await load({ flap: { ...report('flap', stable), generated_at: ts + 60 } });
    assert.equal(q.note, '');
    assert.match(q.time, /^BER 18 Dec, 17:00 · Flap 18 Dec, 17:01$/);
    const p = q.lookup(' LEAF-01 ', 'swp3s0');
    assert.equal(p.state, 'ok');
    assert.deepEqual(Object.fromEntries(p.details), {
        'Pre-FEC BER': '0.00e+0', 'Post-FEC BER': '1.50e-254',
        'Symbol error Δ': '0', 'Flaps · 1h / 24h': '0 / 2'
    });
    for (const [device, intf] of [['leaf-02', 'swp3s0'], ['leaf-01', 'SWP3S0'],
        ['leaf-01', 'swp3'], ['leaf-01', 'swp3s1'], ['leaf-01.foo', 'swp3s0'], [null, null]]) {
        assert.equal(q.lookup(device, intf).state, 'unknown');
    }
});

test('the worst confirmed analyzer grade survives partial samples and missing data', async () => {
    const br = report('ber', { ...good, sample_status: 'insufficient_traffic', status: 'warning',
        symbol_error_delta: 3, severity_reasons: 'PHY symbol errors +3' });
    const p = port(await load({ ber: br, flap: 404 }));
    assert.equal(p.state, 'warning');
    assert.equal(Object.fromEntries(p.details)['BER evidence'], 'PHY symbol errors +3');
    const fr = { ...report('flap', { ...stable, status: 'critical' }), collection_status: 'partial' };
    const q = await load({ ber: br, flap: fr });
    assert.match(q.note, /partial/);
    assert.equal(port(q).state, 'critical');
    assert.equal(port(await load({ ber: new Error('network'), flap: fr })).state, 'critical');
});

test('one switch that was not read does not leave the links of all others unrated', async () => {
    const partial = { collection_status: 'partial' };
    const q = await load({ ber: { ...report('ber', good), ...partial },
        flap: { ...report('flap', stable, { ...stable, device: 'leaf-09' }), ...partial } });
    assert.equal(port(q).state, 'ok');
    assert.match(q.note, /BER coverage is partial/);
    // Its own: the flap report keeps its last reading, BER has none
    assert.deepEqual([q.lookup('leaf-09', 'swp3s0').state, q.lookup('leaf-09', 'swp3s0').ber], ['unknown', 'No sample']);
});

test('missing, ambiguous, stale or malformed samples cannot imply health', async () => {
    for (const changed of [
        { flap: 403 }, { ber: 404 }, { ber: null }, { ber: report('ber') },
        { flap: report('flap', stable, { ...stable, device: 'LEAF-01', status: 'critical' }) },
        ...['baseline', 'idle', 'insufficient_traffic', 'counter_reset'].map(sample_status =>
            ({ ber: report('ber', { ...good, sample_status }) })),
        { flap: { ...report('flap', stable), collection_status: 'partial' } },
        ...[{ domain: 'optical' }, { schema_version: 2 }, { row_count: 2 },
            { collection_status: 'unavailable' }, { generated_at: ts - 70 }, { generated_at: ts + 190 }]
            .map(data => ({ ber: { ...report('ber', good), ...data } })),
        { manifest: { skipped: ['ber'] } }
    ]) assert.equal(port(await load(changed)).state, 'unknown', JSON.stringify(changed));
    const idle = port(await load({ ber: report('ber', { ...good, status: 'unknown', sample_status: 'idle' }) }));
    assert.equal(idle.ber, 'Idle');
    assert.deepEqual(idle.details.map(([key]) => key), ['Flaps · 1h / 24h']);
    const low = port(await load({ ber: report('ber', { ...good, status: 'unknown', sample_status: 'insufficient_traffic' }) }));
    assert.equal(low.ber, 'Insufficient traffic');
    assert.equal(low.state, 'unknown');
});

test('a current manifest and confirmed absence of a stale marker are required for alarms too', async () => {
    const flap = report('flap', { ...stable, status: 'critical' });
    for (const opts of [{ marker: 200 }, { marker: 401 }, { marker: new Error('network') },
        { now: ts + 1831 }, { now: ts - 120 }, { manifest: { status: 'stale' } },
        { manifest: { pipeline_complete: false } }, { manifest: { completed_at: null } }]) {
        const q = await load({ ...opts, flap });
        assert.equal(port(q).state, 'unknown');
        assert.ok(q.note);
        assert.equal(q.time, '');
        assert.deepEqual(port(q).details, []);
    }
});

test('a DNS root dot cannot hide a critical port or collapse different domains and lanes', async()=>{
    const q = await load({ber:report('ber',{...good,device:'LEAF.B.LAB.',status:'critical'})});
    assert.equal(q.lookup('leaf.b.lab','swp3s0').state,'critical');
    assert.equal(q.lookup('leaf.a.lab','swp3s0').state,'unknown');
    assert.equal(q.lookup('leaf.b.lab','swp3s1').state,'unknown');
    assert.equal(port(await load({flap:report('flap',{...stable,device:'leaf-01.'})})).state,'ok');
});
