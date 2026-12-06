// html/film/pulse.html: the 3D film draws the fabric of the NFA that serves it.
//
// Signed in, the film reads three documents NFA already publishes: the
// topology (switches with their layer, cables), the LLDP check and the
// predictive findings. The switches and cables become the fabric, the worst
// LLDP row becomes the miswired cable and the top predictive finding becomes
// the port that skips a beat. Signed out, or with no topology yet, the film
// draws its own example fabric.
//
// The data work of the page sits between its "// <model>" markers and uses
// nothing of the page or of WebGL. That block runs here in node:vm on
// invented documents of the same shape.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const PAGE = fs.readFileSync(new URL('../html/film/pulse.html', import.meta.url), 'utf8');
const BLOCK = PAGE.slice(PAGE.indexOf('// <model>'), PAGE.indexOf('// </model>'));

function load() {
    const context = {
        TAU: Math.PI * 2,
        clamp: (x, a = 0, b = 1) => (x < a ? a : x > b ? b : x),
        lerp: (a, b, t) => a + (b - a) * t,
    };
    vm.createContext(context);
    vm.runInContext(BLOCK + '\n;globalThis.film = { exampleModel, liveModel, layoutModel, DOMAIN_LAYER };', context);
    return context.film;
}
const { exampleModel, liveModel, layoutModel, DOMAIN_LAYER } = load();
// Values out of the vm context compared as plain data.
const plain = value => JSON.parse(JSON.stringify(value));
const near = (actual, expected, places = 3) => actual.forEach((v, i) => assert.ok(Math.abs(v - expected[i]) < 10 ** -places, `${actual} != ${expected}`));

// Three fabrics that share no cable (front end, back end, out of band),
// servers under the back end, and one cable between two servers.
function topology() {
    const nodes = [], links = [];
    const node = (name, layer, managed, icon = 'switch') => nodes.push({ name, layerSortPreference: layer, managed, icon, id: nodes.length, primaryIP: '192.0.2.1' });
    const cable = (a, ai, b, bi) => links.push({ srcDevice: a, srcIfName: ai, tgtDevice: b, tgtIfName: bi, is_missing: 'no' });
    for (let i = 1; i <= 2; i++) node(`fe-spine-${i}`, 14, true);
    for (let i = 1; i <= 4; i++) node(`fe-leaf-${i}`, 15, true);
    node('fe-border-1', 12, true, 'router');
    for (let i = 1; i <= 4; i++) node(`be-spine-${i}`, 21, true);
    for (let i = 1; i <= 8; i++) node(`be-leaf-${i}`, 22, true);
    for (let i = 1; i <= 2; i++) node(`oob-${i}`, 1, true);
    for (let i = 1; i <= 6; i++) node(`host-${i}`, 30, false, 'server');
    for (let s = 1; s <= 2; s++) for (let l = 1; l <= 4; l++) cable(`fe-spine-${s}`, `swp${l}`, `fe-leaf-${l}`, `swp${48 + s}`);
    for (let s = 1; s <= 2; s++) cable('fe-border-1', `swp${s}`, `fe-spine-${s}`, 'swp30');
    for (let s = 1; s <= 4; s++) for (let l = 1; l <= 8; l++) cable(`be-spine-${s}`, `swp${l}s0`, `be-leaf-${l}`, `swp${32 + s}s0`);
    cable('oob-1', 'swp1', 'oob-2', 'swp1');
    for (let h = 1; h <= 6; h++) cable(`be-leaf-${h}`, 'swp1', `host-${h}`, 'eth1');
    cable('host-1', 'eth2', 'host-2', 'eth2');
    cable('be-leaf-1', 'swp2', 'not-in-topology', 'eth1');
    return { nodes, links, timestamp: '2026-01-02 03:04', layerSource: 'config' };
}
const PREDICTIVE = {
    counts: { critical: 2, warning: 2 },
    rows: [
        { device: 'gone-switch', port: 'swp1', severity: 'CRITICAL', horizon_hours: 24, domains: ['optical'], top_reasons: ['unknown device'] },
        { device: 'be-leaf-3', port: 'swp34s0', severity: 'CRITICAL', horizon_hours: 48, domains: ['optical', 'ber', 'prometheus_otel', 'flap', 'not-a-domain'], top_reasons: ['optical RX power sloping down (-0.80 dB/24h)'] },
        { device: 'fe-spine-2', port: null, severity: 'WARNING', domains: ['hardware', 'logs'], top_reasons: ['PSU'] },
        { device: 'be-leaf-5', port: 'swp33s0', severity: 'WARNING', horizon_hours: 72, domains: ['flap'], top_reasons: ['flaps'] },
        { device: 'be-leaf-6', port: 'swp35s0', severity: 'INFO', horizon_hours: 72, domains: ['optical'], top_reasons: [] },
    ],
};
const LLDP = {
    counts: { successful: 40, failed: 1, warnings: 1, no_info: 1, total: 43 },
    rows: [
        { local_device: 'fe-leaf-1', local_port: 'swp49', expected_device: 'fe-spine-1', expected_port: 'swp1', actual_device: 'fe-spine-1', actual_port: 'swp1', status: 'SUCCESS', connection_health: 'LLDP Connection Verified' },
        { local_device: 'oob-2', local_port: 'swp2', expected_device: 'oob-1', expected_port: 'swp2', actual_device: null, actual_port: null, status: 'NO INFO', connection_health: 'No LLDP Response Received' },
        { local_device: 'fe-leaf-3', local_port: 'swp50', expected_device: 'fe-spine-2', expected_port: 'swp3', actual_device: 'fe-spine-1', actual_port: 'swp3', status: 'WARNING', connection_health: 'Wrong Device: Expected fe-spine-2, Got fe-spine-1' },
        { local_device: 'fe-leaf-4', local_port: 'swp49', expected_device: 'fe-spine-1', expected_port: 'swp4', actual_device: null, actual_port: null, status: 'FAILED', connection_health: 'Local Port is DOWN' },
    ],
};

test('the example is the film\'s own fabric, as it was drawn before it could read one', () => {
    const model = exampleModel(), lay = layoutModel(model);
    assert.equal(model.live, false);
    assert.equal(lay.sw.length, 40);
    assert.equal(lay.ep.length, 384);
    assert.equal(lay.links.length, 256);
    const spines = lay.sw.filter(s => s.name.startsWith('spine')), leaves = lay.sw.filter(s => s.name.startsWith('leaf'));
    for (const s of spines) { assert.ok(Math.abs(s.c[1] - 4.6) < 1e-9); assert.ok(Math.abs(Math.hypot(s.c[0], s.c[2]) - 3.4) < 1e-9); }
    for (const s of leaves) { assert.equal(s.c[1], 0); assert.ok(Math.abs(Math.hypot(s.c[0], s.c[2]) - 9.6) < 1e-9); }
    assert.equal(lay.hero.sw.name, 'leaf-06');
    assert.equal(lay.hero.port, 'swp52');
    near(lay.hero.pos, [5.241, 0.05, 7.743], 2);
    assert.equal(lay.problem.sw.name, 'leaf-14');
    near(lay.problem.mid, [-4.95, 2.58, 0.96], 2);
    assert.deepEqual(plain(lay.heroLayers), [0, 1, 2, 7, 11]);
});

test('managed nodes are the switches, the rest are endpoints, and cables need two known ends', () => {
    const model = liveModel(topology(), LLDP, PREDICTIVE);
    assert.equal(model.live, true);
    assert.equal(model.switches.length, 21);
    assert.equal(model.endpoints.length, 6);
    assert.ok(model.switches.some(s => s.name === 'fe-border-1' && s.layer === 12));
    assert.ok(!model.links.some(l => l.a === 'host-1' && l.b === 'host-2'), 'a cable between two endpoints');
    assert.ok(!model.links.some(l => l.b === 'not-in-topology'), 'a cable to a device the topology does not list');
    assert.equal(model.counts.switches, 21);
    assert.equal(model.counts.lldpTotal, 43);
    assert.equal(model.counts.lldpProblems, 3);
    assert.equal(model.counts.when, '2026-01-02 03:04');
});

test('the port that skips a beat is the first published finding on a switch of this fabric', () => {
    const { hero, findings } = liveModel(topology(), LLDP, PREDICTIVE);
    assert.equal(hero.device, 'be-leaf-3');
    assert.equal(hero.port, 'swp34s0');
    assert.equal(hero.severity, 'CRITICAL');
    assert.equal(hero.horizon, 48);
    assert.equal(hero.reason, 'optical RX power sloping down (-0.80 dB/24h)');
    assert.deepEqual(plain(hero.domains), ['optical', 'ber', 'prometheus_otel', 'flap']);
    // INFO rows are not findings; a finding without a horizon gets 48 hours.
    assert.deepEqual(plain(findings.map(f => f.device)), ['fe-spine-2', 'be-leaf-5']);
    const next = liveModel(topology(), LLDP, { rows: PREDICTIVE.rows.slice(2) }).hero;
    assert.equal(next.device, 'fe-spine-2');
    assert.equal(next.port, null);
    assert.equal(next.horizon, 48);
});

test('the miswired cable is the worst LLDP row: wrong switch before port down before no answer', () => {
    const { problem } = liveModel(topology(), LLDP, PREDICTIVE);
    assert.equal(problem.device, 'fe-leaf-3');
    assert.equal(problem.port, 'swp50');
    assert.deepEqual(plain(problem.expected), { device: 'fe-spine-2', port: 'swp3' });
    assert.deepEqual(plain(problem.actual), { device: 'fe-spine-1', port: 'swp3' });
    assert.equal(problem.health, 'Wrong Device: Expected fe-spine-2, Got fe-spine-1');
    const down = liveModel(topology(), { rows: LLDP.rows.filter(r => !r.actual_device || r.status === 'SUCCESS') }, null).problem;
    assert.equal(down.device, 'fe-leaf-4');
    assert.equal(down.actual, null);
    assert.equal(liveModel(topology(), { rows: [LLDP.rows[0]] }, null).problem, null);
    // A row whose local device is not a switch of this fabric is not shown.
    assert.equal(liveModel(topology(), { rows: [{ ...LLDP.rows[2], local_device: 'host-1' }] }, null).problem, null);
});

test('one ring per layer, the lowest layer number on top, and fabrics without a shared cable stand apart', () => {
    const lay = layoutModel(liveModel(topology(), LLDP, PREDICTIVE));
    const at = name => lay.sw.find(s => s.name === name);
    // The fabric of the failing port is the one in the middle.
    assert.equal(lay.hero.sw.name, 'be-leaf-3');
    assert.equal(at('be-spine-1').comp, 0);
    assert.ok(at('be-spine-1').c[1] > at('be-leaf-1').c[1]);
    assert.ok(at('fe-border-1').c[1] > at('fe-spine-1').c[1]);
    assert.ok(at('fe-spine-1').c[1] > at('fe-leaf-1').c[1]);
    const mainRadius = Math.max(...lay.sw.filter(s => s.comp === 0).map(s => Math.hypot(s.c[0], s.c[2])));
    for (const s of lay.sw.filter(s => s.comp !== 0)) assert.ok(Math.hypot(s.c[0], s.c[2]) > mainRadius + 2, s.name);
    // A cable to a lower layer leaves from the outer face, to a higher one from the inner face.
    assert.equal(at('be-spine-2').portAt.get('swp7s0').face, 1);
    assert.equal(at('be-leaf-7').portAt.get('swp34s0').face, -1);
    // Every switch and every port has a place.
    for (const s of lay.sw) { s.c.forEach(v => assert.ok(Number.isFinite(v))); for (const p of s.ports) p.p.forEach(v => assert.ok(Number.isFinite(v))); }
    // The failing port lights the layers of its domains; the BER of both
    // sources is one layer.
    assert.deepEqual(plain(lay.heroLayers), [DOMAIN_LAYER.optical, DOMAIN_LAYER.ber, DOMAIN_LAYER.flap]);
    assert.ok(lay.hero.link >= 0, 'the failing port is a drawn cable');
    assert.ok(lay.problem.wrong && lay.problem.ghost, 'the cable as found and as planned');
    assert.equal(lay.problem.hide.size, 1);
    assert.equal(lay.decoyL.size, 1);
});

test('with nothing flagged the film shows an example port and says so', () => {
    const quiet = liveModel(topology(), { counts: { total: 43 }, rows: [] }, { rows: [] });
    assert.equal(quiet.hero, null);
    assert.equal(quiet.problem, null);
    const lay = layoutModel(quiet);
    assert.equal(lay.hero.example, true);
    assert.equal(lay.problem, null);
    assert.ok(lay.hero.sw.name.startsWith('be-leaf'), 'an example port of the largest fabric');
    assert.ok(lay.hero.port && !lay.hero.port.startsWith('#'));
});

test('a fabric of hundreds of switches keeps the cables the film talks about', () => {
    const doc = { nodes: [], links: [] };
    for (let i = 1; i <= 16; i++) doc.nodes.push({ name: `sp${i}`, layerSortPreference: 3, managed: true, icon: 'switch' });
    for (let i = 1; i <= 560; i++) doc.nodes.push({ name: `lf${i}`, layerSortPreference: 4, managed: true, icon: 'switch' });
    for (let s = 1; s <= 16; s++) for (let l = 1; l <= 560; l++) doc.links.push({ srcDevice: `sp${s}`, srcIfName: `swp${l}`, tgtDevice: `lf${l}`, tgtIfName: `swp${40 + s}` });
    const pred = { rows: [{ device: 'lf333', port: 'swp49', severity: 'CRITICAL', horizon_hours: 24, domains: ['ber'], top_reasons: ['BER'] }] };
    const lldp = { rows: [{ local_device: 'lf77', local_port: 'swp45', expected_device: 'sp5', expected_port: 'swp77', actual_device: 'sp6', actual_port: 'swp77', status: 'WARNING', connection_health: 'Wrong Device' }] };
    const lay = layoutModel(liveModel(doc, lldp, pred));
    assert.equal(lay.links.length, 3600);
    assert.ok(lay.hero.link >= 0, 'the failing port keeps its cable');
    assert.equal(lay.problem.hide.size, 1, 'the miswired cable keeps its cable');
    assert.equal(lay.find.paths, 16);
    assert.equal(lay.find.links.size, 32, 'the ways between the two hosts keep their cables');
    // Boxes shrink so that a ring of 560 still has room between them.
    const ring = lay.sw.filter(s => s.name.startsWith('lf')), gap = Math.PI * 2 * Math.hypot(ring[0].c[0], ring[0].c[2]) / ring.length;
    assert.ok(ring[0].len < gap, `${ring[0].len} >= ${gap}`);
});

test('two hosts across the fabric are found, with every shortest way between their switches', () => {
    const lay = layoutModel(exampleModel()), find = lay.find;
    assert.equal(find.a.name, 'leaf-01');
    assert.equal(find.b.name, 'leaf-17', 'the leaf on the far side of the ring');
    assert.equal(find.ea.name, 'server-01-01');
    assert.equal(find.eb.name, 'server-17-01');
    assert.equal(find.ea.port, 'swp1');
    assert.equal(find.hops, 2);
    assert.equal(find.paths, 8, 'one way over each spine');
    assert.equal(find.links.size, 16);
    // Up from the first leaf (against the cable, which is drawn spine to
    // leaf), then down to the second.
    const steps = [...find.links.values()];
    assert.deepEqual(plain(steps.filter(e => e.hop === 0).map(e => e.dir)), Array(8).fill(-1));
    assert.deepEqual(plain(steps.filter(e => e.hop === 1).map(e => e.dir)), Array(8).fill(1));
    assert.deepEqual(plain([...find.sw].map(([s, hop]) => `${s.name}:${hop}`).filter(x => !x.startsWith('spine'))), ['leaf-01:0', 'leaf-17:2']);
    assert.equal([...find.sw.keys()].filter(s => s.name.startsWith('spine')).length, 8);
    assert.ok(find.la >= 0 && find.lb >= 0, 'both hosts keep their cable');

    // This NFA's fabric: hosts hang under six leaves of the back end.
    const live = layoutModel(liveModel(topology(), LLDP, PREDICTIVE)).find;
    assert.equal(live.a.name, 'be-leaf-1');
    assert.equal(live.b.name, 'be-leaf-5');
    assert.equal(live.ea.name, 'host-1');
    assert.equal(live.hops, 2);
    assert.equal(live.paths, 4);
    assert.equal(live.links.size, 8);
    // Without endpoints the two switches stand for themselves.
    const bare = topology(); bare.nodes = bare.nodes.filter(n => !n.name.startsWith('host-'));
    const alone = layoutModel(liveModel(bare, LLDP, PREDICTIVE)).find;
    assert.equal(alone.ea, null);
    assert.equal(alone.la, -1);
    assert.equal(alone.a.name, 'be-leaf-1');
    assert.equal(alone.b.name, 'be-leaf-5');
});

test('a new switch, the switches of a diff and the drifted one are switches the film has no other use for', () => {
    const lay = layoutModel(exampleModel());
    // The example names its drifted switch; no finding of that kind, and the film picks one and says so.
    assert.equal(lay.drift.sw.name, 'leaf-20');
    assert.equal(lay.drift.example, false);
    const used = [lay.hero.sw.name, lay.problem.sw.name, lay.find.a.name, lay.find.b.name];
    assert.ok(lay.prov.sw.name.startsWith('leaf-'));
    assert.ok(!used.includes(lay.prov.sw.name) && lay.prov.sw !== lay.drift.sw);
    assert.equal(lay.prov.links.size, 8, 'its uplinks');
    assert.equal(lay.prov.elinks.size, 12, 'its hosts');
    assert.equal(lay.changed.length, 6);
    assert.equal(new Set(lay.changed).size, 6);
    for (const s of lay.changed) assert.ok(!used.includes(s.name) && s !== lay.prov.sw && s !== lay.drift.sw, s.name);
    // The same choice every time.
    assert.deepEqual(plain(layoutModel(exampleModel()).changed.map(s => s.name)), plain(lay.changed.map(s => s.name)));

    const quiet = layoutModel(liveModel(topology(), LLDP, PREDICTIVE));
    assert.equal(quiet.drift.example, true);
    assert.ok(quiet.drift.sw.name.startsWith('be-leaf'), 'a switch of the main fabric');
    const rows = [...PREDICTIVE.rows, { device: 'fe-leaf-2', port: null, severity: 'WARNING', domains: ['config-drift'], top_reasons: ['running config changed'] }];
    const drifted = layoutModel(liveModel(topology(), LLDP, { rows })).drift;
    assert.equal(drifted.sw.name, 'fe-leaf-2');
    assert.equal(drifted.example, false);
});

test('a fabric too small for any of that is still drawn', () => {
    const pair = { nodes: [{ name: 'a', managed: true }, { name: 'b', managed: true }], links: [] };
    const lay = layoutModel(liveModel(pair, null, null));
    assert.equal(lay.find, null, 'no way between two switches without a cable');
    assert.ok(lay.prov.sw && lay.drift.sw && lay.changed.length >= 1);
    const one = layoutModel(liveModel({ nodes: [{ name: 'a', managed: true }], links: [] }, null, null));
    assert.equal(one.find, null);
    assert.equal(one.prov.sw.name, 'a');
    assert.equal(one.changed.length, 1);
});

test('documents that are missing or malformed give an empty fabric, never an error', () => {
    for (const args of [[null, null, null], [{ nodes: 'x', links: {} }, { rows: [null, 3, 'x'] }, { rows: 'no' }],
        [{ nodes: [{ name: 5 }, null, { name: '' }, { name: 'a', managed: true }], links: [null, { srcDevice: 'a', tgtDevice: 'a' }] }, { rows: [{}] }, { rows: [{ device: 'a', severity: 'CRITICAL', domains: 'optical' }] }]]) {
        const model = liveModel(...args);
        assert.ok(Array.isArray(model.switches) && Array.isArray(model.links));
    }
    const one = liveModel({ nodes: [{ name: 'a', managed: true }], links: [] }, null, { rows: [{ device: 'a', severity: 'CRITICAL', domains: 'optical' }] });
    assert.equal(one.switches.length, 1);
    assert.deepEqual(plain(one.hero.domains), []);
});
