// Topology v2 device panel: what the published analysis documents say about
// one device, and the redundancy pairs marked on the drawing. The page and
// these tests run the same module.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';

const require = createRequire(import.meta.url);
const D = require('../html/topology/v2-details.js');
const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');

const bgpRow = (device, neighbor, extra = {}) => Object.assign({
    device, neighbor: neighbor + '(swp1) [IPv4 Unicast]', neighbor_ip: neighbor, vrf: 'default',
    address_family: 'IPv4 Unicast', state: 'ESTABLISHED', health: 'HEALTHY', asn: 65001,
}, extra);
const sources = (extra = {}) => Object.assign({
    bgp: { generated_at: 1000, rows: [
        bgpRow('leaf-1', 'spine-1', { asn: 65100 }),
        bgpRow('leaf-1', 'spine-1', { asn: 65100, address_family: 'L2VPN EVPN',
            neighbor: 'spine-1(swp1) [L2VPN EVPN]' }),
        bgpRow('leaf-1', 'spine-2', { asn: 65100, state: 'IDLE', health: 'CRITICAL' }),
        bgpRow('spine-1', 'leaf-1', { asn: 65011 }),
        bgpRow('spine-2', 'leaf-1', { asn: 65011 }),
        bgpRow('spine-1', 'leaf-2', { asn: 65012 }),
        // Seen with two numbers: nothing is said about leaf-2's AS.
        bgpRow('spine-2', 'leaf-2', { asn: 65099, health: 'WARNING' }),
        bgpRow('border-1', 'fw-1', { neighbor: 'exit / fw-1(10.0.0.1)', neighbor_ip: '10.0.0.1', vrf: 'exit', asn: 65200 }),
    ] },
    hardware: { generated_at: 1010, rows: [
        { device: 'leaf-1', health: 'EXCELLENT' }, { device: 'spine-1', health: 'WARNING' }] },
    flap: { generated_at: 1005, rows: [
        { device: 'leaf-1', interface: 'swp1', status: 'ok' },
        { device: 'leaf-2', interface: 'swp1', status: 'warning' },
        { device: 'leaf-2', interface: 'swp2', status: 'critical' },
        { device: 'border-1', interface: 'peerlink', status: 'ok' },
        { device: 'border-2', interface: 'peerlink', status: 'ok' },
        { device: 'border-3', interface: 'peerlink', status: 'ok' }] },
    ber: { generated_at: 1005, rows: [{ device: 'leaf-1', interface: 'swp1', status: 'WARNING' }] },
    optical: { generated_at: 1005, rows: [] },
    mh: { generated_at: 1005, rows: [
        { esi: '03:01', status: 'healthy', reason: 'operational and synchronized',
          device_a: 'leaf-1', bond_a: 'bond1', device_b: 'leaf-2', bond_b: 'bond1' },
        { esi: '03:02', status: 'warning', reason: 'LACP not fully synchronized',
          device_a: 'leaf-1', bond_a: 'bond2', device_b: 'leaf-2', bond_b: 'bond2' },
        { esi: '03:03', status: 'healthy', reason: 'peer PE not found',
          device_a: 'leaf-9', bond_a: 'bond1', device_b: '', bond_b: '' }] },
    drift: { generated_at: 1005, rows: [
        { device: 'spine-2', detected_at: '2026-11-29 10:00:00', lines_added: 1, lines_removed: 0 },
        { device: 'spine-2', detected_at: '2026-11-30 00:00:12', lines_added: 4, lines_removed: 2 }] },
    routes: { generated_at: 1005, rows: [
        { device: 'leaf-1', vrf: 'default', routes_total: 30, bgp_routes: 25, max_ecmp_width: 4 },
        { device: 'leaf-1', vrf: 'red', routes_total: 10, bgp_routes: 8, max_ecmp_width: 2 }] },
    logs: { timestamp: '1970-01-01T00:16:40+00:00', device_counts: {
        'spine-2': { critical: 3, error: 9, warning: 1 }, 'leaf-1': { critical: 0, error: 2, warning: 0 } } },
    assets: { success: true, rows: [
        { device_name: 'leaf-1', role: 'leaf', uptime: 'up-10-weeks-12-hours-8-minutes', status: 'OK' },
        { device_name: 'spine-1', role: 'N/A', uptime: '-', status: 'OK' }] },
    locations: { success: true, locations: { 'LEAF-1': { rack: 'C04', unit: '38' } } },
}, extra);

test('a switch whose bond has lost a VLAN is no backup for the other one', () => {
    // leaf-2 was to be taken down for the night: "ok", and "EVPN-MH with leaf-1" as what backs it up
    const index = D.index(sources({ fabric: { generated_at: 1005, rows: [{ check: 'vlan-missing', severity: 'critical', device_a: 'leaf-1', port_a: 'bond1' }] } }));
    const segments = (name) => index.devices.get(name).mh.find((segment) => segment.bond === 'bond1');
    assert.equal(segments('leaf-2').reason, 'bond1 has no backup: leaf-1 lacks a VLAN on bond1');
    assert.equal(segments('leaf-2').level, 'warn');
    assert.equal(segments('leaf-1').level, 'ok');           // leaf-2 still has all of them, and leaf-1 has the finding itself
    const note = (name, known) => D.bonds({ bonds: { bond1: ['swp1'] } }, known.devices.get(name).mh, new Map()).find((bond) => bond.bond === 'bond1').note;
    assert.equal(note('leaf-2', index), 'EVPN-MH, no backup: leaf-1 lacks a VLAN on bond1');
    assert.equal(note('leaf-1', index), 'EVPN-MH with leaf-2');
    assert.equal(note('leaf-2', D.index(sources())), 'EVPN-MH with leaf-1');
});

test('two address families to one neighbour are one session', () => {
    const detail = D.device(D.index(sources()), 'leaf-1', {});
    assert.deepEqual(detail.routing.sessions, { total: 2, established: 1, unread: 0, waiting: 0, down: 1 });
    assert.deepEqual(detail.routing.families, ['IPv4 Unicast', 'L2VPN EVPN']);
    assert.deepEqual(detail.routing.routes, { vrfs: 2, total: 40, bgp: 33, ecmp: 4 });
});

test('a session that waits for its other end is not down', () => {
    const rows = [['leaf-2(swp51)', 'IDLE', 'WAITING'], ['swp9', 'IDLE', 'WAITING'], ['swp9', 'IDLE', 'CRITICAL'], ['spine-1(swp52)', 'ESTABLISHED', 'HEALTHY']]
        .map(([neighbor, state, health]) => ({ device: 'leaf-9', vrf: 'default', neighbor, state, health }));
    assert.deepEqual(D.device(D.index({ bgp: { generated_at: 1000, rows } }), 'leaf-9', {}).routing.sessions, { total: 3, established: 1, unread: 0, waiting: 1, down: 1 });
});

test('two unnumbered sessions to one spine are two sessions', () => {
    // What the analyzer writes for spine-1(swp1) and spine-1(swp2): one
    // neighbour name, two local ports. One link down is one session down.
    const twoLinks = { bgp: { generated_at: 1000, rows: [
        bgpRow('leaf-9', 'spine-1', { neighbor: 'spine-1(swp1) [IPv4 Unicast]', interface: 'swp1' }),
        bgpRow('leaf-9', 'spine-1', { neighbor: 'spine-1(swp1) [L2VPN EVPN]', interface: 'swp1', address_family: 'L2VPN EVPN' }),
        bgpRow('leaf-9', 'spine-1', { neighbor: 'spine-1(swp2) [IPv4 Unicast]', interface: 'swp2', state: 'IDLE', health: 'CRITICAL' }),
    ] } };
    const detail = D.device(D.index(sources(twoLinks)), 'leaf-9', {});
    assert.deepEqual(detail.routing.sessions, { total: 2, established: 1, unread: 0, waiting: 0, down: 1 });

    // An export from before the interface column: the port is in the name.
    const older = { bgp: { generated_at: 1000, rows: twoLinks.bgp.rows.map(({ interface: _port, ...row }) => row) } };
    assert.deepEqual(D.device(D.index(sources(older)), 'leaf-9', {}).routing.sessions,
        { total: 2, established: 1, unread: 0, waiting: 0, down: 1 });
});

test('a device has the AS its neighbours see it with, when they agree', () => {
    const idx = D.index(sources());
    assert.equal(D.device(idx, 'leaf-1', {}).routing.asn, 65011);
    assert.equal(D.device(idx, 'leaf-2', {}).routing, null);         // two numbers, no rows of its own
    assert.equal(D.device(idx, 'spine-1', {}).routing.asn, 65100);
    // "exit / fw-1(10.0.0.1)" names fw-1, which is not a device here.
    assert.equal(D.device(idx, 'fw-1', {}).level, 'unknown');
});

test('the level is the worst finding and every finding says why', () => {
    const idx = D.index(sources());
    const leaf1 = D.device(idx, 'leaf-1', {});
    assert.equal(leaf1.level, 'crit');
    assert.equal(leaf1.label, 'critical · 3 findings');
    assert.deepEqual(leaf1.findings.map(f => [f.level, f.domain, f.text]), [
        ['crit', 'bgp', 'BGP: 1 critical of 2 sessions'],
        ['warn', 'ber', '1 port with bit errors'],
        ['warn', 'mh', '1 Ethernet segment not healthy: LACP not fully synchronized'],
    ]);
    assert.ok(leaf1.findings.every(f => f.href.startsWith('/')));

    const leaf2 = D.device(idx, 'leaf-2', {});
    assert.deepEqual(leaf2.findings.map(f => [f.level, f.text]), [
        ['crit', '2 ports flapping (1 critical)'],
        ['warn', '1 Ethernet segment not healthy: LACP not fully synchronized']]);

    const spine1 = D.device(idx, 'spine-1', {});
    assert.deepEqual(spine1.findings.map(f => [f.level, f.text]), [['warn', 'Hardware health warning']]);
});

test('log lines flag a device, a configuration change does not', () => {
    const spine2 = D.device(D.index(sources()), 'spine-2', {});
    assert.deepEqual(spine2.findings.map(f => [f.level, f.domain, f.text]), [
        ['warn', 'bgp', 'BGP: 1 warning of 2 sessions'],
        ['warn', 'logs', '3 critical log messages'],
        ['info', 'drift', 'Configuration change detected 2026-11-30 00:00 server time (+4 −2 lines)']]);
    assert.equal(spine2.label, 'warning · 2 findings');

    const good = { generated_at: 1010, rows: [{ device: 'spine-2', health: 'GOOD' }] };
    const quiet = D.device(D.index(sources({ bgp: null, logs: null, hardware: good })), 'spine-2', {});
    assert.equal(quiet.level, 'ok');
    assert.equal(quiet.label, 'ok');
    assert.equal(quiet.findings.length, 1);
});

test('wiring problems come from the drawing and are named first', () => {
    const idx = D.index(sources());
    const detail = D.device(idx, 'leaf-9', { problems: 2, missing: true, unreachable: true });
    assert.deepEqual(detail.findings.slice(0, 2).map(f => [f.level, f.text]), [
        ['crit', 'Unreachable in the last LLDP collection'], ['crit', '2 links with a wiring problem']]);
    assert.equal(D.device(idx, 'leaf-9', { problems: 1 }).findings[0].level, 'warn');
});

test('a VRF without its routes and a broken MLAG pair are findings, not "ok"', () => {
    const row = (vrf, note, status = 'current') => ({ device: 'spine-1', vrf, status, routes_total: 1, bgp_routes: 0, note });
    const idx = D.index({
        hardware: { generated_at: 1000, rows: ['spine-1', 'border-1', 'border-2'].map(device => ({ device, health: 'EXCELLENT' })) },
        routes: { generated_at: 1000, rows: [row('infra', 'all BGP routes lost 10 min ago (34 → 0)'), row('blue', null), row('red', 'VRF disappeared (had 9 routes)')] },
        mlag: { generated_at: 1000, mlag_open: [{ switches: ['border-1', 'border-2'], severity: 'critical', cause: 'border-1 does not see its peer alive' }] },
    });
    const found = name => { const { level, findings } = D.device(idx, name, null); return [level, findings.map(item => item.text), findings[0]?.href]; };
    assert.deepEqual(found('spine-1'), ['crit', ['VRF infra: all BGP routes lost 10 min ago (34 → 0), and 1 VRF more'], '/monitor-results/routes-analysis.html']);
    assert.deepEqual(found('border-2'), ['crit', ['MLAG with border-1: border-1 does not see its peer alive'], '/monitor-results/evpn-mh-analysis.html?view=mlag']);
    // A switch that was not read has a note, too: that is no loss
    const old = D.index({ hardware: { rows: [{ device: 'spine-1', health: 'EXCELLENT' }] }, routes: { rows: [row('-', 'no snapshot', 'missing')] } });
    assert.equal(D.device(old, 'spine-1', null).level, 'ok');
    // Nothing that was read before makes an unreachable switch "ok"
    assert.equal(D.device(old, 'spine-1', { unreachable: true }).level, 'crit');
    assert.match(read('html/topology/v3.html'), /D\.device\(S\.details, n\.name, \{ unreachable: info\.unreachable \}\)/);
});

test('a device no analysis covers is not called healthy', () => {
    const idx = D.index(sources());
    const host = D.device(idx, 'server-1', {});
    assert.equal(host.level, 'unknown');
    assert.equal(host.label, 'no analysis data');
    assert.equal(D.device(null, 'leaf-1', null).level, 'unknown');
    assert.equal(D.device(D.index({}), 'leaf-1', {}).level, 'unknown');
    // A document that could not be read is left out, the rest still counts.
    assert.equal(D.device(D.index({ hardware: sources().hardware }), 'leaf-1', {}).level, 'ok');
});

test('an analysis that could not tell never makes a device ok', () => {
    const only = (extra) => D.device(D.index(Object.assign({}, extra)), 'leaf-1', {});
    const rows = (...list) => ({ generated_at: 1000, rows: list });

    // Hardware without a complete reading, alone and beside a good analysis.
    const blind = only({ hardware: rows({ device: 'leaf-1', health: 'UNKNOWN' }) });
    assert.equal(blind.level, 'unknown');
    assert.deepEqual(blind.findings.map(f => [f.level, f.domain, f.text]),
        [['info', 'hardware', 'Hardware health not known: a sensor reading is missing']]);
    const partly = only({ hardware: rows({ device: 'leaf-1', health: 'UNKNOWN' }),
                          bgp: rows(bgpRow('leaf-1', 'spine-1')) });
    assert.equal(partly.level, 'ok');
    assert.equal(partly.label, 'ok · hardware not known');

    // A session whose state was not read is neither up nor down.
    const unread = only({ bgp: rows(bgpRow('leaf-1', 'spine-1', { state: 'UNKNOWN', health: 'UNKNOWN' })) });
    assert.equal(unread.level, 'unknown');
    assert.deepEqual(unread.routing.sessions, { total: 1, established: 0, unread: 1, waiting: 0, down: 0 });
    assert.deepEqual(unread.findings.map(f => [f.level, f.text]), [['info', 'BGP: state not known for 1 of 1 session']]);

    // A module on a link that is down says nothing about the module.
    const dark = only({ optical: rows({ device: 'leaf-1', interface: 'swp1', health: 'DOWN' },
                                      { device: 'leaf-1', interface: 'swp2', health: 'UNKNOWN' }) });
    assert.equal(dark.level, 'unknown');
    assert.deepEqual(dark.findings.map(f => [f.level, f.text]), [['info', '1 module without light on a link that is down']]);
    assert.equal(only({ optical: rows({ device: 'leaf-1', interface: 'swp1', health: 'GOOD' }) }).level, 'ok');
    assert.equal(only({ ber: rows({ device: 'leaf-1', interface: 'swp1', status: 'UNKNOWN' }) }).level, 'unknown');

    // Routes, log lines and configuration changes judge no device.
    assert.equal(only({ routes: rows({ device: 'leaf-1', vrf: 'default', routes_total: 3 }) }).level, 'unknown');
    // A problem still counts beside a result that is not known.
    assert.equal(only({ hardware: rows({ device: 'leaf-1', health: 'UNKNOWN' }),
                        flap: rows({ device: 'leaf-1', interface: 'swp1', status: 'warning' }) }).level, 'warn');
});

test('a segment whose other device was not read is not called unhealthy', () => {
    const idx = D.index({ mh: { generated_at: 1000, rows: [
        { esi: '03:01', status: 'partial_data', reason: 'leaf-2 was not collected',
          device_a: 'leaf-1', bond_a: 'bond1', device_b: 'Not discovered', bond_b: '\u2014' }] } });
    const leaf1 = D.device(idx, 'leaf-1', {});
    assert.equal(leaf1.level, 'unknown');
    assert.deepEqual(leaf1.findings.map(f => [f.level, f.text]),
        [['info', '1 Ethernet segment not fully read: leaf-2 was not collected']]);
    // The placeholder is no device: not a peer, not a pair, not a name to look up.
    assert.deepEqual(leaf1.peers, []);
    assert.equal(D.bonds(null, leaf1.segments, null)[0].note, 'EVPN-MH, no peer seen');
    assert.deepEqual(D.pairs(idx, () => true), []);
    assert.equal(idx.devices.has('Not discovered'), false);
});

test('role, uptime and place read as text a person would write', () => {
    const idx = D.index(sources());
    const leaf1 = D.device(idx, 'leaf-1', {});
    assert.equal(leaf1.role, 'leaf');
    assert.equal(leaf1.uptime, '10 weeks 12 hours 8 minutes');
    assert.deepEqual([leaf1.rack, leaf1.unit], ['C04', '38']);       // matched whatever the case
    const spine1 = D.device(idx, 'spine-1', {});
    assert.deepEqual([spine1.role, spine1.uptime, spine1.rack], ['', '', '']);
    assert.equal(D.meaningful('Not-Specified'), '');
    assert.equal(D.meaningful('No-Info'), '');
    assert.equal(D.meaningful('MSN4600'), 'MSN4600');
    // A refused Assets answer says nothing.
    assert.equal(D.device(D.index(sources({ assets: { success: false, rows: [] } })), 'leaf-1', {}).role, '');
});

test('bonds name their ports and what backs them up', () => {
    const idx = D.index(sources());
    const table = { bonds: { bond1: ['swp10'], bond2: ['swp11', 'swp12'], bond_fw: ['swp20'], peerlink: ['swp31', 'swp32'] },
                    loopbacks: ['192.0.2.1'] };
    const neighbours = new Map([['swp31', 'border-2'], ['swp32', 'border-2'], ['swp20', 'fw-1']]);
    const rows = D.bonds(table, D.device(idx, 'leaf-1', {}).segments, neighbours);
    assert.deepEqual(rows.map(r => [r.bond, r.ports.join(','), r.kind, r.peer, r.level]), [
        ['bond_fw', 'swp20', '', '', 'ok'],
        ['bond1', 'swp10', 'es', 'leaf-2', 'ok'],
        ['bond2', 'swp11,swp12', 'es', 'leaf-2', 'warn'],
        ['peerlink', 'swp31,swp32', 'mlag', 'border-2', 'ok']]);
    assert.equal(D.loopback(table), '192.0.2.1');
    // Without the scan table the segments are still listed, without ports.
    assert.deepEqual(D.bonds(null, D.device(idx, 'leaf-1', {}).segments, null).map(r => [r.bond, r.ports.length]),
        [['bond1', 0], ['bond2', 0]]);
    assert.deepEqual(D.bonds(null, [], null), []);
    assert.equal(D.loopback(null), '');
});

test('redundancy pairs: shared segments, or two peer links cabled together', () => {
    const idx = D.index(sources());
    const cabled = new Set(['border-1|border-2']);
    const linked = (a, b) => cabled.has(a + '|' + b) || cabled.has(b + '|' + a);
    assert.deepEqual(D.pairs(idx, linked), [
        { a: 'border-1', b: 'border-2', kind: 'MLAG', level: 'ok' },     // border-3 is cabled to neither
        { a: 'leaf-1', b: 'leaf-2', kind: 'EVPN-MH', level: 'warn' },    // once, at its worst segment
    ]);
    assert.deepEqual(D.pairs(null, linked), []);
});

test('a pair is named as the drawing spells it', () => {
    const idx = D.index({ mh: { generated_at: 1000, rows: [
        { esi: '03:01', status: 'healthy', device_a: 'LEAF-1', bond_a: 'b1', device_b: 'leaf-2', bond_b: 'b1' }] },
        flap: { generated_at: 1000, rows: [{ device: 'BORDER-1', interface: 'peerlink', status: 'ok' },
                                           { device: 'BORDER-2', interface: 'peerlink', status: 'ok' }] } });
    const names = new Map(['leaf-1', 'leaf-2', 'border-1', 'border-2'].map(name => [name.toLowerCase(), name]));
    const linked = (a, b) => a === 'border-1' && b === 'border-2';
    assert.deepEqual(D.pairs(idx, linked, name => names.get(name.toLowerCase())).map(p => [p.a, p.b, p.kind]),
        [['border-1', 'border-2', 'MLAG'], ['leaf-1', 'leaf-2', 'EVPN-MH']]);
    // A device the drawing does not have keeps the name it was given.
    assert.deepEqual(D.pairs(idx, () => false, () => '').map(p => [p.a, p.b]), [['LEAF-1', 'leaf-2']]);
});

test('a bracket is drawn only under two neighbours on one row', () => {
    const box = (x, y) => ({ x, y, w: 80, h: 26 });
    const pos = new Map([['a', box(100, 50)], ['b', box(200, 50)], ['c', box(300, 50)], ['d', box(200, 150)]]);
    const at = D.bracket(pos, 'b', 'a');
    assert.equal(at.d, 'M120,65 v5 H180 v-5');
    assert.deepEqual([at.x, at.y], [150, 70]);
    assert.equal(D.bracket(pos, 'a', 'c'), null);          // b stands between them
    assert.equal(D.bracket(pos, 'a', 'd'), null);          // another row
    assert.equal(D.bracket(pos, 'a', 'missing'), null);
});

test('the age of the analysis is said in words', () => {
    assert.equal(D.ago(20), 'just now');
    assert.equal(D.ago(240), '4 min ago');
    assert.equal(D.ago(7500), '2 h 5 min ago');
    assert.equal(D.ago(3 * 86400), '3 days ago');
    assert.equal(D.index(sources()).analysed, 1010);
});

test('only a critical finding is marked on the drawing', () => {
    const page = read('html/topology/v2.html');
    // Warnings stay in the panel and the tooltip.
    assert.match(page, /const flagged = level === 'crit';/);
    assert.doesNotMatch(page, /\.health\.warn/);
    assert.match(page, /a red dot marks a device with a critical analysis finding/);
    // "Problems Only" dims what carries no mark.
    assert.match(page, /g\.classList\.toggle\('calm', g\.__calm && !flagged\);/);
    // The tooltip still says what the analyses think, whatever the level.
    assert.match(page, /'analyses: ' \+ health\.label/);
});

test('the maps take what the Details page takes of the Duplicate report', () => {
    // A leaf that sees sixty hosts without DHCP was "critical · Duplicate IP" with nothing behind it, and a loop was never named
    const rows = [{ finding_type: 'apipa', severity: 'CRITICAL', hosts: 'leaf-01', address: '' }, { finding_type: 'mac', severity: 'WARNING', hosts: 'leaf-01', address: '52:54:00:aa:00:01' },
        { finding_type: 'ip', severity: 'CRITICAL', hosts: 'leaf-02 leaf-03', address: '10.1.1.7' }];
    const open_loops = [{ vlans: ['VLAN 100'], switches: ['leaf-04', 'leaf-05'] }];
    const said = (index, name) => D.device(index, name, null).findings.map(finding => finding.text);
    const maps = D.index({ duplicate: { generated_at: 1766000000, rows }, loops: { generated_at: 1766000000, open_loops } });
    assert.deepEqual(['leaf-01', 'leaf-02', 'leaf-04'].map(name => said(maps, name)), [[], ['Duplicate IP 10.1.1.7'], ['Possible loop in VLAN 100 with leaf-05']]);
    // Details gets both in one document from the server (nfa/device_reports.py)
    assert.deepEqual(said(D.index({ duplicate: { generated_at: 1766000000, rows: [], open_loops } }), 'leaf-05'), ['Possible loop in VLAN 100 with leaf-04']);
});

test('a port that discards is named also when one of its two counters is unknown', () => {
    // nfa-pfc-ecn.json has "at least" for such a port; older releases of the switch have no WRED counter at all
    const rows = [{ device: 'leaf-1', interface: 'swp1', loss_delta: 1200 }, { device: 'leaf-1', interface: 'swp2', loss_delta: null, loss_minimum: 900 },
        { device: 'leaf-1', interface: 'swp3', loss_delta: 0 }, { device: 'leaf-1', interface: 'swp4', loss_delta: null }];
    assert.deepEqual(D.device(D.index({ pfc: { rows } }), 'leaf-1').findings.map((finding) => finding.text), ['2,100 packets discarded on swp1, swp2']);
});

test('the page reads only documents the pipeline already publishes', () => {
    const page = read('html/topology/v2.html');
    assert.match(page, /<script src="v2-layout\.js"><\/script>\s*<script src="v2-details\.js"><\/script>/);
    assert.deepEqual(Object.values(D.SOURCES).filter(url => url.startsWith('/monitor-results/export/')).length, 10);
    // The export of PFC/ECN has every port of the fabric, 19 MB for 500 switches
    assert.equal(D.SOURCES.pfc, '/monitor-results/summary/pfc-ecn-summary.json');
    // Names from the data are written as text, never as markup.
    assert.doesNotMatch(page, /innerHTML/);
    assert.doesNotMatch(read('html/topology/v2-details.js'), /innerHTML|document\./);
    // The internal row number is no longer shown as "Layer".
    assert.doesNotMatch(page, /\['Layer', node\.layer\]/);
});
