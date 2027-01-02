import { test } from 'node:test';
import assert from 'node:assert/strict';
import Matrix from '../html/cabling-matrix.js';
import Layout from '../html/topology/v2-layout.js';
import V3 from '../html/topology/v3-layout.js';

const { buildLinks, sections, railHeadings, groups, hint, topology, classify } = Matrix;
const scan = 'a7'.repeat(16);
const row = (localDevice, localPort, expectedDevice, expectedPort, changes = {}) => ({
    localDevice, localPort, expectedDevice, expectedPort, actualDevice: expectedDevice,
    actualPort: expectedPort, portStatus: 'UP', lldpStatus: 'Pass', ...changes
});
const reverse = (c, changes) => row(c.expectedDevice, c.expectedPort, c.localDevice, c.localPort, changes);
const silent = { lldpStatus: 'No-Info', actualDevice: null, actualPort: null };
const fail = { lldpStatus: 'Fail' };
const cable = row('ew-p1-leaf-01', 'swp1s0', 'gpu-srv-01', 'eth1');
const peer = row('ns-leaf-01', 'swp51', 'ns-spine-01', 'swp1');
const designFor = c => c.design;

test('LLDP status distinguishes mismatches from outages, ambiguous reports and missing evidence', () => {
    for (const [changes, state] of [
        [{ actualDevice: 'gpu-srv-01.lab' }, 'ok'], // canonical match made by the validator
        [{ ...fail, actualDevice: 'gpu-srv-02', actualPort: 'eth2' }, 'device'],
        [{ ...fail, actualDevice: 'GPU-SRV-01', actualPort: 'eth2' }, 'port'],
        [{ ...fail, actualDevice: 'GPU-SRV-01', actualPort: 'ETH1' }, 'port'],
        [{ ...fail, actualPort: null }, 'unknown'],
        [{ ...fail, ambiguity: 'Multiple neighbors', actualDevice: 'Ambiguous' }, 'unknown'],
        [{ ...fail, expectedDevice: 'None', expectedPort: 'None' }, 'unknown'],
        [{ ...fail, actualDevice: null }, 'unknown'],
        [{ localPort: 'N/A' }, 'unknown'],
        [{ actualPort: null }, 'unknown'],
        [{ ...silent, portStatus: 'DOWN' }, 'down'],
        [silent, 'silent']
    ]) assert.equal(classify({ ...cable, ...changes }), state, JSON.stringify(changes));
});

test('only a matching, valid topology scan ID makes No-Info unreachable', () => {
    const data = { nodes: [{ name: 'EW-P1-LEAF-01', icon: 'switch', unreachable: true }] };
    for (const [id, report, expected] of [
        [scan, scan, 'unreachable'], [scan, 'b'.repeat(32), 'silent'],
        [undefined, undefined, 'silent'], ['bad', 'bad', 'silent']
    ]) {
        const nodes = topology({ ...data, lldpScanId: id }, report, Layout, V3);
        const [link] = buildLinks([{ ...cable, ...silent }], { nodes });
        assert.equal(link.state, expected);
        assert.equal(link.plane, 'EW-P1');
        assert.equal(link.rail, '1');
    }
    assert.equal(topology(null, scan, Layout, V3).size, 0);
});

test('topology honors configured plane and rail while inferred layers alone cannot prove a rail', () => {
    const nodes = topology({ layerSource: 'builtin', nodes: [
        { name: 'sw-a', icon: 'switch', layerSortPreference: 1, group: 'EW-P2/Rail 07' },
        { name: 'sw-b', icon: 'switch', layerSortPreference: 2, group: 'EW-P2' },
        { name: 'ew-p1-leaf-01', icon: 'switch', group: 'OOB/Row 2' }
    ] }, scan, Layout, V3);
    const links = buildLinks([row('sw-a', 'swp1', 'gpu-01', 'eth1'), cable], { nodes });
    assert.deepEqual([links[0].fabric, links[0].plane, links[0].rail], ['EW', 'EW-P2', '7']);
    assert.ok(!nodes.get('sw-b').rail);
    assert.equal(links[1].fabric, 'OOB');
    assert.equal(links[1].plane, '');
});

test('collapse reciprocal observations only and keep every port in parallel and unplanned links', () => {
    const next = row('ns-leaf-01', 'swp52', 'ns-spine-01', 'swp2');
    const reverseFail = reverse(peer, { ...fail, actualPort: 'swp53' });
    const extra = { ...peer, ...fail, expectedDevice: 'None', expectedPort: 'None' };
    const links = buildLinks([peer, next, reverseFail, reverse(next), peer, extra, extra]);
    assert.deepEqual(links.map(l => l.obs.length), [2, 2, 1, 1, 1]);
    assert.equal(new Set(links.map(l => l.id)).size, 5);
    assert.equal(links[0].obs[0].c, reverseFail);
    assert.deepEqual(links.map(l => l.state), ['port', 'ok', 'ok', 'unknown', 'unknown']);
    const [section] = sections(links.slice(0, 2));
    assert.deepEqual(section.rows.get('ns-leaf-01').get('ns-spine-01'), links.slice(0, 2));
    assert.equal(buildLinks([peer, reverse(peer, { expectedDevice: 'NS-LEAF-01' })]).length, 1);
    assert.equal(buildLinks([peer, reverse(peer, { expectedPort: 'SWP51' })]).length, 2);
});

test('quality and wiring severities are independent and a missing sample cannot certify both ends', () => {
    for (const [left, right, expected] of [
        ['ok', 'ok', 'ok'], ['ok', undefined, 'unknown'], ['warning', 'unknown', 'warning'],
        ['warning', 'critical', 'critical']
    ]) {
        const qualityFor = (device, port) => {
            assert.equal(port, device === peer.localDevice ? peer.localPort : peer.expectedPort);
            const state = device === peer.localDevice ? left : right;
            return state && { state };
        };
        const [link] = buildLinks([peer, reverse(peer)], { qualityFor });
        assert.deepEqual([link.state, link.qState], ['ok', expected]);
    }
    const [link] = buildLinks([reverse(peer, silent), { ...peer, ...fail, actualDevice: 'ns-spine-02' }]);
    assert.deepEqual([link.state, link.qState], ['device', 'unknown']);
});

test('one mixed scan preserves all fabrics and places mispatches by the expected peer', () => {
    const links = buildLinks([
        { ...cable, ...fail, actualDevice: 'oobm-tor-02' },
        row('ew-p2-leaf-02', 'swp1', 'gpu-srv-01', 'eth10'),
        row('ew-p1-leaf-10', 'swp5', 'gpu-srv-10', 'eth10'),
        row('ew-p1-leaf-02', 'swp2', 'gpu-srv-02', 'eth2'),
        row('ew-p1-leaf-01', 'swp51', 'ew-p1-spine-01', 'swp1'),
        row('ew-p2-leaf-01', 'swp51', 'ew-p2-spine-01', 'swp1'),
        peer, row('ns-spine-01', 'swp49', 'ns-sspine-02', 'swp2'),
        row('oobm-tor-02', 'swp49', 'oobm-spine-01', 'swp1'),
        row('ns-leaf-01', 'swp1', 'storage-01', 'eth1'),
        row('border-01', 'swp1', 'external-fw-01', 'eth1'),
        row('ew-p1-leaf-01', 'swp7', 'ns-leaf-01', 'swp8'),
        row('arbitrary', 'p1', 'other', 'p2'),
        row('sw-a', 'p1', 'sw-b', 'p2', { design: { connection_type: 'mgmt' } }),
        row('sw-a', 'p2', 'sw-c', 'p2', { design: { connection_type: 'storage' } })
    ], { designFor });
    assert.deepEqual(links.map(l => l.fabric), [
        'EW', 'EW', 'EW', 'EW', 'EW', 'EW', 'NS', 'NS', 'OOB', 'NS', 'Edge', 'Interconnect',
        'Other', 'OOB', 'Storage'
    ]);
    assert.deepEqual(links.slice(8, 11).map(l => l.type), ['Switch', 'Storage', 'Edge']);
    const all = sections(links);
    assert.equal(all.flatMap(s => s.links).length, links.length);
    const [gpu] = all.filter(s => s.compute);
    assert.deepEqual(gpu.rowNames, ['gpu-srv-01', 'gpu-srv-02', 'gpu-srv-10']);
    assert.deepEqual(gpu.colNames, ['ew-p1-leaf-01', 'ew-p1-leaf-02', 'ew-p1-leaf-10', 'ew-p2-leaf-02']);
    assert.equal(gpu.rows.get('gpu-srv-01').get(cable.localDevice)[0].state, 'device');
    assert.equal(all.filter(s => s.links.includes(links[4]) || s.links.includes(links[5])).length, 2);
    assert.deepEqual(sections([]), []);
});

test('a server with the rack in its name is no leaf', () => {
    const nodes = topology({ nodes: [
        ...['r01-leaf1', 'tor-r01', 'su1-r4'].map(name => ({ name, icon: 'switch', managed: true })),
        ...['r01-srv05', 'compute-r03-n07'].map(name => ({ name, icon: 'server' }))
    ] }, scan, Layout, V3);
    const seen = (known, ...names) => buildLinks(names.map(name => row(...name.split(' '), 'eth1')), { nodes: known }).map(l => [l.title, l.type]);
    assert.deepEqual(seen(nodes, 'r01-leaf1 swp5 r01-srv05', 'tor-r01 swp7 compute-r03-n07', 'su1-r4 swp1 r01-srv05'),
        [['Host ↔ Leaf', 'Host'], ['Host ↔ ToR', 'Host'], ['Host ↔ Leaf', 'Host']]);
    // The name alone, without a map of this scan
    assert.deepEqual(seen(new Map(), 'r01-leaf1 swp5 r01-srv05', 'su1-r4 swp1 gpu-01'), [['Host ↔ Leaf', 'Host'], ['GPU ↔ Leaf', 'GPU']]);
});

test('a switch that NFA reads is no server, whatever it is called for', () => {
    const names = ['gpu-leaf-01', 'storage-leaf-01', 'sw-srv-r01', 'r01-srv-sw1', 'srv-sw1', 'spine-01'];
    const nodes = topology({ nodes: [...names.map(name => ({ name, icon: 'switch', managed: true })), { name: 'node11', icon: 'server' }] }, scan, Layout, V3);
    const seen = (known, far) => names.slice(0, 5).map(name => buildLinks([row(name, 'swp1', far, 'eth1')], { nodes: known })[0]).map(l => [l.title, l.type, l.fabric]);
    assert.deepEqual(seen(nodes, 'spine-01'), [['Leaf ↔ Spine', 'Switch', 'Other'], ['Leaf ↔ Spine', 'Storage', 'Storage'],
        ['Leaf ↔ Spine', 'Switch', 'Other'], ['Leaf ↔ Spine', 'Switch', 'Other'], ['Device ↔ Spine', 'Switch', 'Other']]);
    assert.deepEqual(seen(nodes, 'node11').map(link => link[0]), ['Host ↔ Leaf', 'Host ↔ Leaf', 'Host ↔ Leaf', 'Host ↔ Leaf', 'Host ↔ Device']);
    // The name alone says nothing better, and nor does a category of the user that makes it a server
    assert.deepEqual(seen(new Map(), 'spine-01').map(link => link[0]), ['GPU ↔ Spine', 'Storage ↔ Spine', 'Host ↔ Spine', 'Host ↔ Spine', 'Host ↔ Spine']);
    // A server can stand in the list of devices as well
    const listed = topology({ nodes: ['dgx-01', 'srv01-r01', 'storage-7'].map(name => ({ name, icon: 'server', managed: true, matched: false })) }, scan, Layout, V3);
    assert.deepEqual(['dgx-01', 'srv01-r01', 'storage-7'].map(name => buildLinks([row('leaf-01', 'swp1', name, 'eth1')], { nodes: listed })[0].title),
        ['GPU ↔ Leaf', 'Host ↔ Leaf', 'Storage ↔ Leaf']);
    const other = topology({ nodes: [{ name: 'gpu-leaf-01', icon: 'server', managed: true, matched: true }] }, scan, Layout, V3);
    assert.equal(seen(other, 'spine-01')[0][0], 'GPU ↔ Spine');
});

test('the leaves of one rail have headings that tell them apart', () => {
    const headings = (leaves, show) => {
        const [section] = sections(buildLinks(leaves.map((leaf, i) => row(leaf, 'swp1', 'gpu-01', 'eth' + i))));
        assert.ok(section.compute);
        return [...railHeadings(section, show).values()];
    };
    assert.deepEqual(headings(['ew-p1-su1-leaf-r1', 'ew-p1-su1-leaf-r2', 'ew-p1-su2-leaf-r1', 'ew-p1-su2-leaf-r2']), ['R1 su1', 'R1 su2', 'R2 su1', 'R2 su2']);
    assert.deepEqual(headings(['ew-p1-leaf-01', 'ew-p1-leaf-02', 'ew-p2-leaf-01']), ['R1', 'R2', 'R1']);
    assert.deepEqual(headings(['ew-p1-su1-leaf-r1', 'ew-p1-su2-leaf-r1'], name => name.replace('ew-p1-su1-leaf', 'Hall A')), ['R1 Hall A r1', 'R1 ew p1 su2 leaf r1']);
});

test('a crossed pair needs two unambiguous planned ports with each other’s actual peers', () => {
    const first = { ...cable, ...fail, actualPort: 'eth2' };
    const other = row('ew-p1-leaf-02', 'swp1', 'gpu-srv-01', 'eth2', { ...fail, actualPort: 'eth1' });
    const both = buildLinks([first, other]);
    assert.ok(both.every(l => l.swap));
    assert.deepEqual(both.map(l => l.other), [other, first]);
    for (const data of [[first], [first, other, other], [first, { ...other, actualPort: 'eth4' }],
        [first, { ...other, ambiguity: 'Ambiguous' }], [first, reverse(first, { ...fail, actualPort: 'swp42' })]]) {
        assert.ok(buildLinks(data).every(l => !l.swap));
    }
});

test('both switches reporting a swapped pair still contribute two physical links', () => {
    const second = row(peer.localDevice, 'swp52', 'ns-spine-02', 'swp1');
    const mismatched = (c, other) => ({
        ...c, ...fail, actualDevice: other.expectedDevice, actualPort: other.expectedPort
    });
    const links = buildLinks([mismatched(peer, second), mismatched(second, peer),
        mismatched(reverse(peer), reverse(second)), mismatched(reverse(second), reverse(peer))]);
    assert.equal(links.length, 2);
    for (const l of links) {
        assert.equal(l.swap, true);
        assert.equal(l.state, 'device');
        assert.deepEqual(l.obs.map(o => o.state), ['device', 'port']);
    }
    const device = groups(links).find(g => g.kind === 'Device');
    assert.equal(device.wrong, 2);
});

test('confirmed shared paths and multi-box trays give distinct, scope-local hints', () => {
    const route = (rack, tray, box, change = {}) => ({
        ...fail, actualPort: 'eth99', ...change, design: {
            peer_rack: rack, compute_tray_id: tray, shuffle_box_id: box, cassette_id: 'A'
        }
    });
    const links = buildLinks([
        { ...cable, ...route('R1', 'T1', 'B1') },
        row(cable.localDevice, 'swp2', 'gpu-srv-02', 'eth1', route('R1', 'T2', 'B1')),
        row('ew-p1-leaf-02', 'swp1', 'gpu-srv-01', 'eth2', route('R1', 'T1', 'B2')),
        row('ew-p2-leaf-01', 'swp1', 'gpu-srv-03', 'eth9', route('R2', 'T1', 'B2', silent)),
        row('ns-leaf-01', 'swp1', 'gpu-srv-01', 'eth17', route('R1', 'T1', 'B1'))
    ], { designFor });
    groups(links);
    const group = (kind, i = 0) => links[i].groups.find(g => g.kind === kind);
    for (const kind of ['Shuffle box', 'Cassette']) {
        assert.equal(group(kind).wrong, 2);
        assert.match(hint(group(kind)), /share this path/i);
        assert.notEqual(group(kind), group(kind, 4));
    }
    assert.match(hint(group('Compute tray')), /NIC order/);
    assert.match(hint(group('Rail')), /leaf ports/);
    assert.match(hint(group('Plane')), /across rails/);
    assert.notEqual(group('Rail'), group('Rail', 3));
    assert.notEqual(group('Compute tray'), group('Compute tray', 3));
    assert.equal(group('Device').wrong, 2);
    assert.match(hint(group('Compute tray', 3)), /no confirmed miswire/i);
    groups([links[0]]);
    assert.equal(group('Shuffle box').wrong, 1);
    assert.doesNotMatch(hint(group('Shuffle box')), /share this path/i);
});

test('guessed, conflicting or absent designs cannot create tray or shuffle box groups', () => {
    const design = { shuffle_box_id: 'SB1', compute_tray_id: 'T1' };
    for (const key of ['local_port_guess', 'peer_port_guess', 'unresolved']) {
        const links = buildLinks([{ ...cable, design: { ...design, [key]: true } }], { designFor });
        assert.ok(!groups(links).some(g => ['Shuffle box', 'Compute tray'].includes(g.kind)));
    }
    const links = buildLinks([{ ...peer, design }, reverse(peer, { design: { ...design, shuffle_box_id: 'SB2' } }),
        cable], { designFor });
    assert.equal(links[0].conflict, true);
    const all = groups(links);
    assert.ok(!all.some(g => ['Shuffle box', 'Compute tray'].includes(g.kind)));
    assert.match(hint(all[0]), /all visible links/i);
});

test('case changes do not multiply racks, trays or shared path evidence', () => {
    for (const rack of ['R1','r1','R2']) {
        const links = buildLinks([1,2].map(i => row('ew-p1-leaf-0'+i, 'swp1', 'gpu-0'+i, 'eth1', {
            ...fail, actualPort:'eth2', design:{compute_tray_id:'T1', shuffle_box_id:'SB1'}
        })), {designFor, rackFor:name=>name==='gpu-01' ? 'R1' : rack});
        const all = groups(links), trays = all.filter(g=>g.kind==='Compute tray');
        const box = all.find(g=>g.kind==='Shuffle box');
        assert.equal(trays.length, rack==='R2' ? 2 : 1);
        assert.equal(trays[0].label, 'R1 / T1');
        assert.equal(box.paths.size, trays.length);
        assert.equal(/several trays/i.test(hint(box)), rack==='R2');
    }
});

test('unknown racks scope tray labels to one device and cannot corroborate shared paths', () => {
    const links = buildLinks([1,2].map(i => row('ew-p1-leaf-0'+i, 'swp1', 'gpu-0'+i, 'eth1', {
        ...fail, actualPort:'eth2', design:{compute_tray_id:'T1', shuffle_box_id:'S'+i}
    })), {designFor});
    const trays = groups(links).filter(g=>g.kind==='Compute tray');
    assert.deepEqual(trays.map(g=>[g.label,g.wrong]), [['gpu-01 / T1',1],['gpu-02 / T1',1]]);
    for (const group of trays) assert.doesNotMatch(hint(group), /NIC order/);
    links[1].shuffle_box_id = links[0].shuffle_box_id;
    links[1].compute_tray_id = 'T2';
    const box = groups(links).find(g=>g.kind==='Shuffle box');
    assert.equal(box.paths.size, 0);
    assert.doesNotMatch(hint(box), /several trays/i);
});

test('a DNS root dot preserves topology, reachability and the domain of the switch', () => {
    const nodes = topology({lldpScanId:scan,nodes:[
        {name:'leaf.b.lab',group:'EW-P2/Rail 7',icon:'switch',unreachable:true}
    ]},scan,Layout,V3);
    const [same,other] = buildLinks(['LEAF.B.LAB.','leaf.a.lab'].map(localDevice=>({
        ...cable,...silent,localDevice
    })),{nodes});
    assert.deepEqual([same.state,same.plane,same.rail],['unreachable','EW-P2','7']);
    assert.equal(other.state,'silent');
});
