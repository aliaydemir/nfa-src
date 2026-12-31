// Run with node --test nfa/test_topology_v3_routing.mjs. No browser or network required.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = readFileSync(new URL('../html/tracepath.html', import.meta.url), 'utf8');
const scripts = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(match => match[1]);
const hash = '#src=10.0.0.1&dst=10.0.0.2&srcVrf=blue&dstVrf=green';
const search = '?source_ip=10.0.0.1&dest_ip=10.0.0.2&vrf=blue&dst_vrf=green';
const tick = () => new Promise(resolve => setImmediate(resolve));

function inferred({ source_ip, dest_ip, vrf, dst_vrf }) {
    const reverse = source_ip === '10.0.0.2';
    return {
        source_ip, destination: dest_ip, path_basis: 'cached-fib-active-lldp-inference',
        data_quality: { complete: true, timestamp: 't1', lldp: { available: true, timestamp: 't2' } },
        path: [
            { role: 'endpoint_src', device: source_ip },
            { role: 'source', device: reverse ? 'leaf-b' : 'leaf-a', vrf },
            { role: 'ecmp', devices: reverse ? ['s2', 's1'] : ['s1', 's2'] },
            { role: 'destination', device: reverse ? 'leaf-a' : 'leaf-b', vrf: dst_vrf },
            { role: 'endpoint_dst', device: dest_ip },
        ],
    };
}

async function start({ fragment = hash, query = '', authorized = true, trace = inferred, vrfs = ['default'], detect } = {}) {
    const fields = Object.fromEntries([...page.matchAll(/\bid="([^"]+)"/g)].map(([, id]) => [id, {
        value: '', parentElement: {}, events: {},
        replaceChildren(...options) { this.options = options; },
        addEventListener(type, cb) { this.events[type] = cb; },
        setAttribute(name, value) { this[name] = value; },
        removeAttribute(name) { delete this[name]; },
    }]));
    const actions = [], calls = [];
    const context = vm.createContext({
        URLSearchParams, AbortController, setTimeout, clearTimeout, console,
        window: { location: { hash: fragment, search: query } },
        document: { getElementById: id => fields[id], createElement: () => ({}) },
        NFAAuth: { check: async () => authorized },
        async fetch(url, { signal } = {}) {
            const { action, ...params } = Object.fromEntries(new URL(url, 'https://test.invalid').searchParams);
            actions.push(action);
            let data;
            if (action === 'get-vrfs') data = { vrfs: await vrfs };
            else if (action === 'scan-status') data = { current_count: 2, stale_count: 0 };
            else if (action === 'find-ip-vrf') data = { vrfs: await detect(params.ip) };
            else {
                assert.equal(action, 'trace-path-ip');
                calls.push(params);
                data = await trace(params, signal);
            }
            return { ok: true, json: async () => data, text: async () => JSON.stringify(data) };
        },
    });
    vm.runInContext(scripts.find(s => s.includes('function tracePath(')), context);
    await vm.runInContext(scripts.find(s => s.includes('NFAAuth.check()')), context);
    await tick();
    return { fields, context, actions, calls, output: () => fields.resultsContent.innerHTML };
}

test('the auth gate runs before metadata and handoff, even with a legacy query', async () => {
    const { actions, fields } = await start({ query: search, authorized: false });
    assert.deepEqual(actions, []);
    assert.equal(fields.sourceIp.value, '');
});

test('topology prefill suppresses auto-run and late metadata keeps manual selections', async () => {
    let finish;
    const vrfs = new Promise(resolve => { finish = resolve; });
    const { fields, calls, actions } = await start({ query: search, vrfs });
    assert.equal(fields.sourceIp.value, '10.0.0.1');
    assert.equal(fields.destinationIp.value, '10.0.0.2');
    assert.equal(fields.srcVrfSelect.value, 'blue');
    assert.equal(fields.dstVrfSelect.value, 'green');
    fields.sourceIp.events.blur.call(fields.sourceIp);
    fields.destinationIp.events.blur.call(fields.destinationIp);
    assert.deepEqual(actions, ['scan-status', 'get-vrfs']);
    fields.dstVrfSelect.value = 'blue';
    fields.dstVrfSelect.events.change();
    finish(['default', 'infra']);
    await tick();
    assert.equal(fields.srcVrfSelect.value, 'blue');
    assert.equal(fields.dstVrfSelect.value, 'blue');
    assert.ok(fields.srcVrfSelect.options.some(option => option.value === 'infra'));
    assert.equal(calls.length, 0);
});

test('invalid IPv4 or VRF handoff cannot fall through to query auto-run', async () => {
    for (const fragment of ['#src=10.0.0.256', '#dst=10.0.00.1', '#srcVrf=%3Cimg%3E', '#dstVrf=' + 'x'.repeat(65)]) {
        const { fields, calls } = await start({ fragment, query: search });
        assert.match(fields.resultsInfo.textContent, /Invalid topology link/);
        assert.equal(fields.sourceIp.value, '');
        assert.equal(calls.length, 0);
    }
});

test('legacy query still auto-runs exactly one trace', async () => {
    const { calls, output } = await start({ fragment: '', query: search });
    assert.deepEqual(calls, [Object.fromEntries(new URLSearchParams(search))]);
    assert.match(output(), /leaf-a/);
});

test('compare reverses both endpoint VRFs and addresses, ignoring order within ECMP', async () => {
    const { calls, context, output, fields } = await start();
    assert.equal(calls.length, 0);
    assert.match(page, /id="compareBtn" onclick="tracePath\(true\)"/);
    await context.tracePath(true);
    assert.deepEqual(calls, [
        { source_ip: '10.0.0.1', dest_ip: '10.0.0.2', vrf: 'blue', dst_vrf: 'green' },
        { source_ip: '10.0.0.2', dest_ip: '10.0.0.1', vrf: 'green', dst_vrf: 'blue' },
    ]);
    assert.match(output(), /Same switch groups in reverse order/);
    assert.match(output(), /10\.0\.0\.2 \(green\) → 10\.0\.0\.1 \(blue\)/);
    assert.equal(fields.compareBtn.disabled, false);
});

function enterIp(field, ip) {
    field.value = ip;
    field.events.input.call(field);
    field.events.blur.call(field);
}

test('compare uses both detected VRFs regardless of which lookup returns first', async () => {
    for (const order of [[1, 2], [2, 1]]) {
        const pending = new Map();
        const { context, fields, calls } = await start({
            fragment: '',
            detect: ip => new Promise(resolve => pending.set(ip, resolve)),
        });
        enterIp(fields.sourceIp, '10.0.0.1');
        enterIp(fields.destinationIp, '10.0.0.2');
        for (const host of order) {
            pending.get('10.0.0.' + host)([host === 1 ? 'blue' : 'green']);
            await tick();
        }
        await context.tracePath(true);
        assert.deepEqual(calls.map(q => [q.vrf, q.dst_vrf]), [['blue', 'green'], ['green', 'blue']]);
    }
});

test('manual VRFs for overlapping IPs survive refocus until the destination changes', async () => {
    const vrfs = ['blue', 'green'];
    const { context, fields, calls } = await start({ fragment: '', vrfs, detect: () => vrfs });
    enterIp(fields.sourceIp, '10.0.0.1');
    enterIp(fields.destinationIp, '10.0.0.2');
    await tick();
    for (const field of [fields.srcVrfSelect, fields.dstVrfSelect]) {
        field.value = 'green';
        field.events.change();
    }
    fields.destinationIp.events.blur.call(fields.destinationIp);
    await tick();
    await context.tracePath(true);
    assert.deepEqual(calls.map(q => [q.vrf, q.dst_vrf]), [['green', 'green'], ['green', 'green']]);
    enterIp(fields.destinationIp, '10.0.0.3');
    await tick();
    assert.equal(fields.dstVrfSelect.value, '');
    await context.tracePath();
    assert.equal(calls.at(-1).dst_vrf, '');
});

test('auto does not pick the alphabetically first tenant on overlapping addresses', async () => {
    for (const order of [[1, 2], [2, 1]]) {
        const pending = new Map();
        const { context, fields, calls } = await start({
            fragment: '', detect: ip => new Promise(resolve => pending.set(ip, resolve)),
        });
        enterIp(fields.sourceIp, '10.0.0.1');
        enterIp(fields.destinationIp, '10.0.0.2');
        for (const host of order) {
            pending.get('10.0.0.' + host)(host === 1 ? ['red'] : ['blue', 'green', 'red']);
            await tick();
        }
        await context.tracePath();
        assert.deepEqual(calls.map(q => [q.vrf, q.dst_vrf]), [['red', '']]);
    }
});

test('an unverified manual source VRF survives refocus until the address changes', async () => {
    for (const result of [null, [], ['blue'], ['blue', 'green']]) {
        let reply = ['blue', 'green'];
        const { fields, context, calls } = await start({
            fragment: '', vrfs: reply,
            detect() {
                if (!reply) throw new Error('HTTP 503');
                return reply;
            },
        });
        enterIp(fields.sourceIp, '10.0.0.1');
        enterIp(fields.destinationIp, '10.0.0.2');
        await tick();
        for (const field of [fields.srcVrfSelect, fields.dstVrfSelect]) {
            field.value = 'green';
            field.events.change();
        }
        reply = result;
        fields.sourceIp.events.blur.call(fields.sourceIp);
        await tick();
        assert.equal(fields.srcVrfWarning.hidden, !!result?.includes('green'));
        if (!fields.srcVrfWarning.hidden) assert.match(fields.srcVrfWarning.textContent, /green/);
        await context.tracePath(true);
        assert.deepEqual(calls.map(q => [q.vrf, q.dst_vrf]), [['green', 'green'], ['green', 'green']]);
        reply = ['blue'];
        enterIp(fields.sourceIp, '10.0.0.3');
        await tick();
        assert.equal(fields.srcVrfSelect.value, 'blue');
        assert.equal(fields.srcVrfWarning.hidden, true);
    }
});

test('an obsolete destination lookup cannot replace a new result or manual choice', async () => {
    const pending = new Map();
    const { fields } = await start({
        fragment: '', vrfs: ['blue', 'green'],
        detect: ip => new Promise(resolve => pending.set(ip, resolve)),
    });
    enterIp(fields.destinationIp, '10.0.0.1');
    enterIp(fields.destinationIp, '10.0.0.2');
    pending.get('10.0.0.2')(['green']);
    await tick();
    pending.get('10.0.0.1')(['blue']);
    await tick();
    assert.equal(fields.dstVrfSelect.value, 'green');
    enterIp(fields.destinationIp, '10.0.0.3');
    fields.dstVrfSelect.value = 'blue';
    fields.dstVrfSelect.events.change();
    pending.get('10.0.0.3')(['green']);
    await tick();
    assert.equal(fields.dstVrfSelect.value, 'blue');
});

test('only comparable evidence produces a first differing hop', async () => {
    for (const [change, message] of [
        [data => { data.path[2].devices = ['s3']; }, /differ at forward hop 2/],
        [data => { data.data_quality.timestamp = 't3'; }, /Different scan times/],
        [data => { data.data_quality.lldp.available = false; }, /Return · Partial/],
        [data => { delete data.path_basis; }, /Return · Partial/],
        [data => { data.path[0].device = '10.0.0.3'; }, /Return · Partial/],
        [data => { data.path[2].devices = []; data.path[2].device = 'Spine summary'; }, /Return · Partial/],
        [data => { data.warnings = [{ message: 'Stale <scan>' }]; }, /Stale &lt;scan&gt;/],
        [data => { data.egress_resolved = false; }, /Return · Partial/],
        [data => { data.path = []; }, /Return · Unavailable/],
        [() => { throw new Error('<offline>'); }, /&lt;offline&gt;/],
    ]) {
        const { context, output } = await start({ trace(params) {
            const data = inferred(params);
            if (params.source_ip === '10.0.0.2') change(data);
            return data;
        } });
        await context.tracePath(true);
        assert.match(output(), /Forward · Inferred/);
        assert.match(output(), message);
        assert.doesNotMatch(output(), /Same switch groups|<offline>|<scan>/);
    }
});

test('clear cancels both in-flight traces and late responses cannot overwrite the reset', async () => {
    const signals = [];
    const { context, fields, output } = await start({ trace(params, signal) {
        signals.push(signal);
        return new Promise(resolve => signal.addEventListener('abort', () => resolve(inferred(params))));
    } });
    const running = context.tracePath(true);
    assert.equal(fields.compareBtn.disabled, true);
    assert.equal(signals.length, 2);
    context.clearResults();
    await running;
    assert.ok(signals.every(signal => signal.aborted));
    assert.match(output(), /placeholder-text/);
    assert.equal(fields.compareBtn.disabled, false);
});

test('Auto comparison reuses the resolved destination VRF on the return path', async () => {
    for (const leak of [false,true]) {
        const {context,fields,calls,output} = await start({
            fragment:'', vrfs:['blue','red'], detect:ip=>ip.endsWith('.1') ? ['red'] : ['blue','red'],
            trace(params) {
                if (params.source_ip === '10.0.0.2') {
                    if (!params.vrf) return {error:'Multiple VRFs'};
                    return inferred(params);
                }
                const result = inferred({...params,dst_vrf:'red'});
                if (leak) result.route_leak = {from_vrf:'blue',to_vrf:'red'};
                return result;
            }
        });
        enterIp(fields.sourceIp,'10.0.0.1');
        enterIp(fields.destinationIp,'10.0.0.2');
        await tick();
        await context.tracePath(true);
        assert.deepEqual(calls.map(q=>[q.vrf,q.dst_vrf]),[['red',''],[leak ? 'blue' : 'red','red']]);
        assert.match(output(),/Return · Inferred/);
        assert.equal(fields.dstVrfSelect.value,'');
    }
});

test('an explicit destination VRF correction replaces the stale return lookup exactly once', async () => {
    for (const leak of [false, true]) {
        const {context,fields,calls,output} = await start({trace(params) {
            if (params.source_ip === '10.0.0.2') {
                if (params.vrf !== 'red') return {error:'Not in green'};
                return inferred(params);
            }
            const result = inferred({...params,dst_vrf:leak?'blue':'red'});
            if (leak) result.route_leak = {from_vrf:'red', to_vrf:'blue'};
            result.warnings = [{code:'destination_vrf_corrected',requested_vrf:'green',detected_vrf:'red'}];
            return result;
        }});
        await context.tracePath(true);
        assert.deepEqual(calls.map(q=>[q.vrf,q.dst_vrf]),[['blue','green'],['green','blue'],['red','blue']]);
        assert.equal(fields.dstVrfSelect.value,'green');
        assert.match(output(),/Destination VRF requested green, used red/);
        assert.match(output(),/Return · Inferred/);
        assert.doesNotMatch(output(),/Not in green/);
    }
});

test('a failed forward route can still confirm the return endpoint VRF', async () => {
    for (const valid of [true,false]) {
        const {context,calls,output} = await start({trace(params) {
            if (params.source_ip === '10.0.0.2')
                return params.vrf === 'red' ? inferred(params) : {error:'wrong VRF'};
            return {error:'No usable route',
                resolved_endpoints: {source_ip:params.source_ip, destination:valid ? params.dest_ip : '10.0.0.3',
                    source_vrf:'blue', destination_vrf:'red'},
                warnings:[{code:'destination_vrf_corrected',requested_vrf:'green',detected_vrf:'red'}]};
        }});
        await context.tracePath(true);
        assert.equal(calls.length,valid ? 3 : 2);
        assert.match(output(),/Forward · Unavailable/);
        assert.match(output(),valid ? /Return · Inferred/ : /Return · Unavailable/);
    }
});

test('an uncorroborated VRF warning cannot redirect the comparison', async () => {
    const {context,calls} = await start({trace(params) {
        const result = inferred(params);
        result.warnings = [{code:'destination_vrf_corrected',requested_vrf:'green',detected_vrf:'red'}];
        return result;
    }});
    await context.tracePath(true);
    assert.deepEqual(calls.map(q=>[q.vrf,q.dst_vrf]),[['blue','green'],['green','blue']]);
});

test('a stalled stale return lookup cannot consume the timeout for the corrected VRF', async () => {
    let stale;
    const {context,output} = await start({trace(params, signal) {
        if (params.source_ip === '10.0.0.2') {
            if (params.vrf === 'red') return inferred(params);
            stale = signal;
            return new Promise(resolve => signal.addEventListener('abort', () => resolve({error:'stale'})));
        }
        const result = inferred({...params,dst_vrf:'red'});
        result.warnings = [{code:'destination_vrf_corrected', requested_vrf:'green', detected_vrf:'red'}];
        return result;
    }});
    const running = context.tracePath(true);
    await tick();
    if (!stale.aborted) context.clearResults();
    await running;
    assert.ok(stale.aborted);
    assert.match(output(), /Return · Inferred/);
});

test('swap, IP and VRF edits clear completed traces, including the old heading and tooltip', async () => {
    for (const input of ['swap','sourceIp','destinationIp','srcVrfSelect','dstVrfSelect']) {
        const {context,fields,output} = await start({detect:() => ['blue']});
        await context.tracePath(input.endsWith('Select'));
        assert.match(output(), /leaf-a/);
        assert.ok(fields.resultsInfo.textContent);
        if (input === 'swap') context.swapSrcDst();
        else if (input.endsWith('Ip')) enterIp(fields[input], '10.0.0.3');
        else {
            fields[input].value = 'red';
            fields[input].events.change();
        }
        await tick();
        assert.match(output(), /placeholder-text/, input);
        assert.equal(fields.resultsInfo.textContent, '', input);
        assert.equal(fields.resultsInfo.title, undefined, input);
    }
});

test('the warnings of a path stand on the page, with the switches and the age', async () => {
    let warnings = [
        { code: 'partial_snapshot', message: 'One or more device snapshots are stale or unavailable.', devices: ['leaf-1', 'leaf-2', 'leaf-3', 'leaf-4', 'leaf-5', 'leaf-7'] },
        { code: 'stale_snapshot', message: 'Fabric data is older than the Tracepath freshness threshold.', age_seconds: 2700 },
        { code: 'silent_port', message: 'LLDP is silent on leaf-9 swp1.', devices: ['leaf-9'] },
        { code: 'transit_port_unresolved', message: 'A routed transit exit has no active LLDP neighbor.', device: 'spine-1' },
        { code: 'border_route_rejected', message: 'A border has no usable route for the destination.', omitted_borders: ['border-2'] },
        { code: 'unknown_egress', message: 'No verified exit in the source VRF.' }];
    const { context, fields } = await start({ detect: () => ['blue'], trace: params => ({ ...inferred(params), warnings }) });
    let shown;
    fields.resultsWarnings.replaceChildren = (...items) => { shown = items.map(item => item.textContent); };
    await context.tracePath();
    assert.deepEqual(shown, ['One or more device snapshots are stale or unavailable (leaf-1, leaf-2, leaf-3, leaf-4, leaf-5 and 1 more).',
        'Fabric data is older than the Tracepath freshness threshold (45 min old).', 'LLDP is silent on leaf-9 swp1.',
        'A routed transit exit has no active LLDP neighbor (spine-1).', 'A border has no usable route for the destination (border-2).',
        'No verified exit in the source VRF.']);
    assert.equal(fields.resultsWarnings.hidden, false);
    warnings = [];
    await context.tracePath();
    assert.deepEqual([shown, fields.resultsWarnings.hidden], [[], true]);
});
