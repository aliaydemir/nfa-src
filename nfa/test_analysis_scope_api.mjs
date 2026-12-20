import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../html/css/analysis-scope.js', import.meta.url), 'utf8');
const all = {fabric: 'all', plane: 'all', state: 'all'};
const scope = {fabric: 'EW', plane: 'EW-P2', state: 'commissioning'};
const status = '/tracking-api.sh?action=status';
const topology = '/topology/topology.js';
const json = data => ({ok: true, json: async () => data});
const script = text => ({ok: true, text: async () => text});
const device = (hostname, role, state = 'commissioning') => ({hostname, role, state});

function tab(fetch, storage = new Map()) {
    const window = {};
    const sessionStorage = {
        getItem: key => storage.get(key) ?? null,
        setItem: (key, value) => storage.set(key, value),
        removeItem: key => storage.delete(key)
    };
    vm.runInNewContext(source, {window, fetch, sessionStorage});
    return window.NFAAnalysisScope;
}

test('the shell and report frames share a tab-local scope and retain the legacy state', () => {
    const storage = new Map([['nfa_tracking_view', 'handed_over']]);
    const shell = tab(null, storage), frame = tab(null, storage);
    assert.deepEqual({...shell.read()}, {...all, state: 'handed_over'});
    assert.equal(shell.label(shell.read()), 'Handed Over');
    assert.deepEqual({...shell.save(scope)}, scope);
    assert.equal(storage.get('nfa_tracking_view'), 'commissioning');
    assert.deepEqual({...frame.read()}, scope);
    assert.equal(frame.label(scope), 'EW-P2 · Commissioning');
    assert.equal(frame.label({fabric: 'NS'}), 'NS');
    assert.equal(frame.fabricLabel('EW'), 'Compute (EW)');
    assert.deepEqual({...tab().read()}, all);
    assert.equal(frame.active(scope), true);
    assert.deepEqual({...shell.save({})}, all);
    assert.equal(storage.get('nfa_tracking_view'), 'all');
    assert.equal(frame.active(frame.read()), false);
    assert.equal(frame.label(frame.read()), 'All Switches');
});

test('a failed storage write leaves the previous selection intact', () => {
    const storage = new Map();
    const api = tab(null, storage);
    api.save(scope);
    storage.set = (key, value) => {
        if (key === 'nfa_tracking_view') throw new Error('Quota exceeded');
        return Map.prototype.set.call(storage, key, value);
    };
    assert.throws(() => api.save(all), /Quota exceeded/);
    assert.deepEqual({...api.read()}, scope);
});

test('inventory roles distinguish fabrics and planes across switch tiers without fetching topology', async () => {
    const rows = [
        device('border', 'border_leaf'), device('spine', 'ns_super_spine'),
        device('ns-role-wins', 'compute_p2_spine'), device('x', 'compute_p10_leaf'),
        device('y', 'compute_p1_leaf'), device('z', 'compute_p2_leaf', 'handed_over'),
        device('tor', 'oob_tor'), device('EW-P1-leaf', 'oob_spine')
    ];
    const calls = [];
    const api = tab(async (url, options) => {
        calls.push([url, options.cache]);
        return json({success: true, devices: rows});
    });
    const devices = await api.load();
    assert.deepEqual(calls, [[status, 'no-store']]);
    assert.deepEqual([...api.fabrics(devices)], ['EW', 'NS', 'OOB', 'Border']);
    assert.deepEqual([...api.planes(devices, 'EW')], ['EW-P1', 'EW-P2', 'EW-P10']);
    assert.deepEqual([...api.planes(devices, 'NS')], []);
    assert.deepEqual(devices.filter(d => api.matches(d, scope)).map(d => d.hostname), ['ns-role-wins']);
    assert.deepEqual({...devices[2]}, {...rows[2], fabric: 'EW', plane: 'EW-P2'});
    assert.equal('fabric' in rows[2], false);
    assert.equal(devices[7].fabric, 'OOB');
    assert.equal(devices[7].plane, '');
});

test('EW1 and EW2 role prefixes select the same planes as compute_p1 and compute_p2', async () => {
    const api = tab(null);
    const rows = await api.enrich([device('a', 'EW1_leaf'), device('b', 'ew2-spine'), device('c', 'compute_p2_leaf')]);
    assert.deepEqual([...api.planes(rows, 'EW')], ['EW-P1', 'EW-P2']);
    assert.deepEqual(rows.filter(d => api.matches(d, scope)).map(d => d.hostname), ['b', 'c']);
});

test('topology supplies missing groups for inventory switches only, without inferring planes from rails', async () => {
    const nodes = [
        {name: 'a', group: 'be/be-p2'}, {name: 'B.', group: 'Compute/Plane 4'},
        {name: 'c', group: 'EW-P1/Rail 7'}, {name: 'd', group: 'EW/Rail 2'},
        {name: 'e', group: 'Frontend/Pod 1'}, {name: 'f', group: 'Storage/Pod 2'},
        {name: 'g', group: 'OOB'}, {name: 'other', group: 'Unused'}
    ];
    const calls = [];
    const api = tab(async url => {
        calls.push(url);
        return script('var topologyData = ' + JSON.stringify({nodes}) + ';');
    });
    const devices = await api.enrich([
        device('a', null), device('b', 'compute_leaf'), device('c', 'leaf'), device('d', 'leaf'),
        device('e', 'spine'), device('f', null), device('g', 'compute_p3_leaf'), device('r2', 'rail_3')
    ]);
    assert.deepEqual(calls, [topology]);
    assert.deepEqual([...api.fabrics(devices)], ['EW', 'NS', 'Storage', 'Unclassified']);
    assert.deepEqual([...api.planes(devices, 'all')], ['EW-P1', 'EW-P2', 'EW-P3', 'EW-P4']);
    assert.deepEqual(devices.map(d => d.plane), ['EW-P2', 'EW-P4', 'EW-P1', '', '', '', 'EW-P3', '']);
    assert.equal(api.matches(devices[3], scope), false);
    assert.equal(api.matches(devices[3], {fabric: 'EW'}), true);
    assert.equal(api.matches(devices[7], {fabric: 'Unclassified'}), true);
});

test('absent or invalid topology leaves only explicit naming clues and never executes script', async () => {
    for (const response of [{ok: false}, script('window.NFAAnalysisScope.save({fabric:"NS"});')]) {
        const api = tab(async () => response);
        const devices = await api.enrich([
            device('ew-p7-leaf-02.lab', 'leaf'), device('oobm-tor-01', null),
            device('p01-leaf-07.ew-p1.lab', null), device('ew-rail-7', 'compute_leaf')
        ]);
        assert.deepEqual({...api.read()}, all);
        assert.deepEqual(devices.map(d => d.fabric), ['EW', 'OOB', 'Unclassified', 'EW']);
        assert.deepEqual([...api.planes(devices)], ['EW-P7']);
    }
});

test('bare pods, rails and unmanaged neighbors do not identify a switch plane', async () => {
    const nodes = [
        {name: 'leaf-1', group: 'P1'}, {name: 'leaf-2', group: 'Rail 2'},
        {name: 'leaf-3', group: 'EW/P1', managed: false},
        {name: 'leaf-4', group: 'EW/P1', managed: true},
        {name: 'ew-p3-spine-1', group: 'Pod 1'}, {name: 'leaf-5', group: 'EW/Pod 2'}
    ];
    const api = tab(async () => script('var topologyData = ' + JSON.stringify({nodes}) + ';'));
    const devices = await api.enrich(nodes.map(node => device(node.name, 'leaf')));
    assert.deepEqual(devices.map(d => d.plane), ['', '', '', 'EW-P1', 'EW-P3', '']);
    assert.deepEqual([...api.fabrics(devices)], ['EW', 'Unclassified']);
});

test('selection distinguishes unfiltered from no matches and intersects all three filters', async () => {
    const devices = [device('A', 'compute_p2_spine'), device('B', 'compute_p2_leaf', 'handed_over')];
    const calls = [];
    const api = tab(async url => {
        calls.push(url);
        return json({success: true, devices});
    });
    assert.equal((await api.selection()).names, null);
    assert.deepEqual(calls, []);
    api.save(scope);
    const selection = await api.selection();
    assert.deepEqual({...selection.scope}, scope);
    assert.deepEqual([...selection.names], ['a']);
    for (const filter of [{plane: 'EW-P99'}, {fabric: 'NS', plane: 'EW-P2'}, {fabric: 'Retired'}]) {
        api.save(filter);
        assert.equal((await api.selection()).names.size, 0);
    }
    devices.length = 0;
    api.save({state: 'commissioning'});
    assert.equal((await api.selection()).names.size, 0);
});

test('a filtered report fails closed when tracking cannot be verified or the caller aborts', async () => {
    for (const response of [
        {...json({success: true, devices: []}), ok: false},
        json({success: false}), json({success: true}), json({success: true, devices: [{}]})
    ]) {
        const api = tab(async () => response);
        api.save(scope);
        await assert.rejects(api.selection(), /could not be verified/);
    }
    const controller = new AbortController();
    const api = tab(async (url, options) => {
        assert.equal(options.signal, controller.signal);
        if (url === status) return json({success: true, devices: [device('a', null)]});
        controller.abort();
        throw controller.signal.reason;
    });
    api.save(scope);
    await assert.rejects(api.selection(controller.signal), {name: 'AbortError'});
});

test('unavailable topology is not a verified empty plane or fabric', async () => {
    const rows = [device('leaf-01', 'leaf')];
    let reply = {ok: false, status: 503};
    const api = tab(async url => url === topology ? reply : json({success: true, devices: rows}));
    api.save(scope);
    await assert.rejects(api.selection(), /Topology unavailable/);
    reply = script('var topologyData = {};');
    await assert.rejects(api.selection(), /Topology unavailable/);
    reply = script('var topologyData = {"nodes":[]};');
    assert.equal((await api.selection()).names.size, 0);
    reply = {ok: false};
    api.save({state:'commissioning'});
    assert.deepEqual([...(await api.selection()).names], ['leaf-01']);
    rows[0].role = 'compute_leaf';
    api.save({fabric:'EW'});
    assert.deepEqual([...(await api.selection()).names], ['leaf-01']);
});

test('scope identity normalizes DNS root dots without merging different domains', async () => {
    const api = tab(async () => json({success: true, devices: [
        device('Leaf-01.A.Example.', 'compute_p2_leaf'),
        device('Leaf-01.B.Example', 'compute_p1_leaf')
    ]}));
    api.save(scope);
    const {names} = await api.selection();
    assert.ok(names.has(api.hostKey('leaf-01.a.example')));
    assert.ok(!names.has(api.hostKey('leaf-01.b.example.')));
});
