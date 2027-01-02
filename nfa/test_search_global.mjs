// Exercise the real global search handler with in-memory CGI responses.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = readFileSync(new URL('../html/search.html', import.meta.url), 'utf8');
const sections = [
    ['function collectDataWarnings(', 'function invalidateTabData('],
    ['function escapeHtml(', 'function showPageError('],
    ['async function globalSearch(', 'function renderBestMatchResults('],
];
const script = sections.map(([start, end]) =>
    page.slice(page.indexOf(start), page.indexOf(end, page.indexOf(start)))).join('\n');
const ip = '10.1.2.10', mac = '00:00:00:00:02:10';

async function search(term, { routes = [], arp = [], locations = [], names = [], response = () => ({}) }) {
    const output = { style: {} };
    const fields = { globalSearchInput: { value: term }, globalSearchResults: output };
    const ctx = vm.createContext({
        document: { getElementById: name => fields[name] },
        beginRequest: () => 1, isCurrentRequest: () => true,
        apiFetchJson: async url => {
            const args = new URL(url, 'https://test.invalid').searchParams;
            const metadata = response(args.get('action'), args.get('search'), args.get('related_ip'));
            if (args.get('action') === 'search-cached-routes') {
                return { success: true, complete: true, ...metadata, vrf_routes: routes.length ? { red: routes } : {},
                    route_coverage: { red: { expected_device_count: routes.length } } };
            }
            if (args.get('action') === 'search-names') return { success: true, entries: names, total: names.length + (names.more || 0), checked: 1798783200, ...metadata };
            const entries = args.get('action') === 'search-cached-arp' ? arp :
                args.get('search') === mac ? locations : [];
            return { success: true, entries, ...metadata };
        },
    });
    vm.runInContext(script, ctx);
    await ctx.globalSearch();
    assert.doesNotMatch(output.innerHTML, /Search failed|lookup unavailable/);
    return output.innerHTML.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');
}

test('a server is looked up by its name, an address is not', async () => {
    const place = (device, port, rest) => ({ name: 'srv-01', name_port: 'eth0', device, port, heard: false, instead: '', down: false, unread: false, ...rest });
    const names = Object.assign([place('leaf-01', 'swp1', { heard: true }), place('leaf-02', 'swp1', { down: true }), place('leaf-03', 'swp1', { unread: true }),
        place('leaf-04', 'swp1', { instead: '<b>srv-09 eth0' }), place('leaf-05', 'swp1')], { more: 2 });
    const text = await search('srv-01', { names });
    assert.match(text, /^ Connected To \(5 of 7\) LLDP of \d{4}-\d\d-\d\d \d\d:\d\d:\d\d srv-01 eth0 → leaf-01 , swp1 srv-01 eth0 → leaf-02 , swp1 in the design; the port is down /);
    assert.match(text, /leaf-03 , swp1 in the design; leaf-03 was not read .*leaf-04 , swp1 in the design; LLDP hears &lt;b&gt;srv-09 eth0 there .*leaf-05 , swp1 in the design; LLDP hears nothing there/);
    assert.doesNotMatch(text, /No results found/);
    assert.match(await search('srv-02', {}), /No results found for "srv-02"/);
    const asked = [];
    await search('10.1.2', { response(action) { asked.push(action); return {}; } });
    assert.deepEqual(asked, ['search-cached-mac', 'search-cached-arp']);
});

test('a prefix is answered with what can be searched, not with "no results"', async () => {
    let asked = 0;
    const text = await search('10.254.1.16/31', { response() { asked++; return {}; } });
    assert.match(text, /A prefix cannot be searched\. Search an address in it, such as 10\.254\.1\.16/);
    assert.match(await search('2001:DB8::/64', { response() { asked++; return {}; } }), /A prefix cannot be searched\. Search an address in it, such as 2001:DB8::/);
    assert.equal(asked, 0);
});

test('the time above the rows stays that of the scan they are of', async () => {
    // A tab that was open over night said "2m ago, Last Updated 07:23" above rows of 06:53
    let open = 'arp', rows = [], scan = { success: true, timestamp: '2026-12-31T06:53:00Z', age_minutes: 2, device_count: 55, current_count: 55 };
    const elements = {}, element = id => (elements[id] ||= { innerHTML: '', textContent: '', classList: { contains: () => id === 'tab-' + open } });
    const page = vm.createContext({ Date, Math, document: { getElementById: element, querySelector: selector => rows.find(tab => selector.includes(`#${tab}Results `)) || null }, escapeHtml: String,
        tabResultConfigs: { arp: { results: 'arpResults' }, mac: { results: 'macResults' } },
        setLastUpdated: timestamp => { element('last-updated').textContent = timestamp; }, apiFetchJson: async () => scan });
    const source = readFileSync(new URL('../html/search.html', import.meta.url), 'utf8');
    vm.runInContext(source.slice(source.indexOf('        const shownScan = {};'), source.indexOf('        // ============ FABRIC SCAN')), page);
    const said = async loading => { await page.checkScanStatus(loading); return [element('last-updated').textContent.slice(11, 16), element('scanStatus').innerHTML.replace(/<[^>]*>/g, '')]; };
    assert.deepEqual(await said(), ['06:53', '55 devices • 2m ago']);
    scan = { ...scan, timestamp: '2026-12-31T07:23:00Z', age_minutes: 1 };
    assert.deepEqual(await said(), ['07:23', '55 devices • 1m ago']);       // nothing was loaded: there is no old row
    assert.deepEqual(await said('arp'), ['07:23', '55 devices • 1m ago']);  // Load
    rows = ['arp'];
    scan = { ...scan, timestamp: '2026-12-31T19:23:00Z', age_minutes: 3 };
    const old = ['07:23', '55 devices • 12h ago • a newer scan is there, load again'];
    assert.deepEqual(await said(), old);
    // Each table has its own time: a load of another one, or the box above them, gave ARP the time of the new scan
    assert.deepEqual([await said('mac'), await said('global')], [old, old]);
    [open, rows] = ['mac', ['arp', 'mac']];
    assert.deepEqual(await said(), ['19:23', '55 devices • 3m ago']);
    open = 'arp';
    assert.deepEqual([await said(), await said('arp')], [old, ['19:23', '55 devices • 3m ago']]);
    // The box above the tables: a host that was asked for at two o'clock stood under the time of the scan of half past
    [open, rows] = ['mac', ['globalSearch']];
    assert.deepEqual(await said('global'), ['19:23', '55 devices • 3m ago']);
    scan = { ...scan, timestamp: '2026-12-31T19:53:00Z', age_minutes: 3 };
    assert.deepEqual(await said(), ['19:23', '55 devices • 33m ago • a newer scan is there, load again']);
    // "No results found" is an answer of its time as well: the host may be there by now
    rows = ['globalSearch >'];
    page.document.querySelector = selector => (selector === '#globalSearchResults > *' ? {} : null);
    assert.deepEqual(await said(), ['19:23', '55 devices • 33m ago • a newer scan is there, load again']);
    assert.match(source, /function beginRequest\(scope\) \{\n +void checkScanStatus\(scope\);/);
    assert.match(source, /void checkScanStatus\(\); {5}\/\/ each table has its own time/);
});

test('one scan change retries the join, repeated changes never link an old IP to a new port', async () => {
    for (const repeated of [false, true]) {
        let passes = 0;
        const text = await search(ip, {
            arp: [{ mac, ip, device: 'leaf1' }],
            locations: [{ mac, device: 'leaf1', interface: 'swp42' }],
            response(action, query) {
                if (action === 'search-cached-mac' && query === ip) passes++;
                return { snapshot_id: query === mac || (passes > 1 && !repeated) ? 'second' : 'first' };
            },
        });
        assert.equal(passes, 2);
        assert.equal(text.includes('swp42'), !repeated);
        assert.equal(text.includes('Fabric Scan changed'), repeated);
    }
});

test('bond candidate joins obey the same retry limit and warning handling as the primary lookup', async () => {
    for (const mode of ['once', 'always', 'truncated', 'failed']) {
        let passes = 0;
        const text = await search(ip, {
            arp: [{ mac, ip, device: 'leaf1' }],
            locations: [{ mac, device: 'leaf1', interface: 'bond4' }],
            response(action, query) {
                if (action === 'search-cached-mac' && query === ip) passes++;
                if (query !== 'bond4') return { snapshot_id: passes };
                const mismatch = mode === 'always' || (mode === 'once' && passes === 1);
                return { snapshot_id: mismatch ? 9 : passes, success: mode !== 'failed',
                    truncated: mode === 'truncated', total: 502, returned_total: 500,
                    entries: ['leaf1', 'leaf2'].map(device => ({
                        device, interface: 'bond4', bond_ports: [mismatch ? 'swpNew' : 'swp6'],
                    })) };
            },
        });
        assert.doesNotMatch(text, /swpNew/);
        assert.equal(passes, ['once', 'always'].includes(mode) ? 2 : 1);
        if (mode === 'once') assert.match(text, /swp6/);
        if (mode === 'always') assert.match(text, /Fabric Scan changed/);
        if (mode === 'truncated') assert.match(text, /bond4 .*500 of 502/);
        if (mode === 'failed') assert.match(text, /Bond candidates could not be retrieved/);
    }
});

test('failed and incomplete ARP observations are diagnostic only', async () => {
    for (const state of ['FAILED', 'INCOMPLETE']) {
        const arp = [{ mac, ip, state, device: 'leaf1', interface: 'vlan20' }];
        const text = await search(ip, { arp, locations: [{ mac, device: 'leaf1', vlan: '20', interface: 'swp7' }] });
        assert.match(text, new RegExp(state));
        assert.doesNotMatch(text, /Cross Reference|swp7/);
        assert.doesNotMatch(await search(mac, { arp }), /Cross Reference/);
    }
});

test('the secondary MAC lookup keeps partial results and reports its own limits', async () => {
    for (const [metadata, expected] of [
        [{ truncated: true, total: 502, returned_total: 500 }, /500 of 502/],
        [{ warnings: ['device missing'] }, /device missing/],
        [{ success: false }, /MAC locations could not be retrieved/],
    ]) {
        const text = await search(ip, {
            arp: [{ mac, ip, device: 'leaf1' }],
            response: (action, query) => query === mac ? metadata : {},
        });
        assert.match(text, expected);
        assert.match(text, /ARP Table Matches/);
    }
});

test('remote tunnel MACs and mismatched ARP evidence do not identify a local port', async () => {
    const arp = [{ device: 'leaf1', mac, ip, interface: 'vlan20' }];
    const locations = [{ device: 'leaf1', mac, interface: 'swp22', vlan: '20' },
        { device: 'leaf2', mac, interface: 'vx20', remote: true },
        { device: 'leaf2', mac, interface: 'vni20', remote_vtep: '10.0.0.2' }];
    const text = await search(ip, { arp, locations });
    assert.match(text, /swp22/);
    assert.doesNotMatch(text, /vx20|vni20/);
    arp[0].snapshot_status = 'mismatched';
    const stale = await search(ip, { arp, locations });
    assert.match(stale, /leaf1 \(mismatched\)/);
    assert.doesNotMatch(stale, /swp22|Cross Reference/);
});

test('current MAC observations precede stale SVI matches at the display limit', async () => {
    const arp = [{ device: 'leaf1', mac, ip, interface: 'vlan20' }];
    const locations = Array.from({ length: 60 }, (_, i) =>
        ({ mac, device: 'leaf1', interface: 'swp' + i, vlan: '20', snapshot_status: 'stale' }));
    locations.push({ mac, device: 'leaf2', interface: 'swp82', vlan: '30' });
    const text = await search(ip, { arp, locations });
    assert.match(text, /swp82 .*leaf1 \(stale\)/);
});

test('the number of devices names them at a click', async () => {
    // "12/550 devices" said how many have the route, not which.
    const route = { prefix: '10.1.2.0/24', nexthop: '10.0.0.1', interface: 'swp1', protocol: 'bgp' };
    const markup = async options => {
        const ctx = vm.createContext({});
        vm.runInContext(script + '\nthis.named = namedDevices;', ctx);
        return options(ctx.named);
    };
    const cell = await markup(named => named('2/3 devices', ['leaf10', 'leaf2', 'leaf2', '', null]));
    assert.match(cell, /^<details><summary[^>]*>2\/3 devices<\/summary><div[^>]*>leaf2<br>leaf10<\/div><\/details>$/);
    assert.equal(await markup(named => named('0/3 devices', undefined)), '0/3 devices');
    assert.match(await markup(named => named('1 <b>', ['<img src=x>'])), /1 &lt;b&gt;.*&lt;img src=x&gt;/);
    const text = await search(ip, { routes: ['leaf2', 'leaf10'].map(device => ({ ...route, device })),
        response: action => action === 'search-cached-routes' ? {} : {} });
    assert.match(text, /2\/2 devices leaf2 leaf10/);
});

test('ECMP consistency compares addresses and ports while ignoring order and repetition', async () => {
    const route = (device, members) => ({ device, prefix: '10.1.2.0/24', nexthop: 'ECMP',
        protocol: 'bgp', ecmp_nexthops: members.map(([ip, port]) => ({ ip, interface: port })) });
    const a = ['10.0.0.1', 'swp1'], b = ['10.0.0.2', 'swp2'];
    const results = other => search(ip, { routes: [route('leaf-01', [a, b]), route('leaf-02', other)] });
    assert.match(await results([b, a, b]), /✓ 2\/2 devices/);
    for (const other of [[a, [b[0], 'swp3']], [['10.0.0.3', 'swp1'], b]]) {
        const text = await results(other);
        assert.doesNotMatch(text, /✓/);
        assert.equal(text.match(/1\/2 devices/g).length, 2);
        assert.match(text, /10.0.0.1 via swp1/);
    }
});

test('MAC cross-reference preserves each port and VLAN, matching SVI first', async () => {
    const device = 'leaf-02';
    const arp = [{ device, mac, ip, interface: 'vlan20', vrf: 'red' }];
    const a = { device, mac, interface: 'swp3', vlan: '10' };
    const b = { device, mac, interface: 'swp4', vlan: '20' };
    for (const locations of [[a, b, a], [b, a]]) {
        let lookup;
        const text = await search(ip, { arp, locations, response(action, query, related) {
            if (query === mac) lookup = related;
        } });
        assert.equal(lookup, ip);
        assert.match(text, /MAC Table Matches 2 shown/);
        assert.match(text, /swp4 20 .*swp3 10/);
    }
});

test('subnet lookup leads with current local ARP, retaining other devices and VRFs', async () => {
    const local = { device: 'leaf-02', mac, ip, interface: 'vlan20', vrf: 'red', state: 'REACHABLE' };
    const remote = { ...local, device: 'leaf-01', extern_learn: true, state: 'NOARP' };
    const stale = { ...local, device: 'leaf-03', snapshot_status: 'stale' };
    const other = { ...local, device: 'leaf-04', vrf: 'blue' };
    for (const arp of [[remote, stale, local, other], [local, local, remote, stale, other]]) {
        const text = await search('10.1.2', { arp });
        assert.match(text, /ARP Table Matches 4 shown/);
        assert.match(text, /leaf-02 .*leaf-04 .*leaf-01 \(remote\).*leaf-03 \(stale\)/);
    }
});

test('an address of a switch itself is named first, a shared gateway as one line', async () => {
    const found = owners => search(ip, { response: action => (action === 'search-cached-arp' ? { owners } : {}) });
    assert.match(await found([{ device: 'spine-01', interface: 'lo', vrf: 'default' }]),
        /Switch Address 10\.1\.2\.10 → spine-01 , lo default/);
    const shared = await found([1, 2, 3, 4, 5, 6, 7].map(number => ({
        device: `leaf-0${number}`, interface: 'vlan20-v0', vrf: 'red' })));
    assert.match(shared, /→ leaf-01, leaf-02, leaf-03, leaf-04, leaf-05 and 2 more , vlan20-v0 red/);
    assert.equal(shared.match(/→/g).length, 1);
    // The same loopback address in three VRFs of one switch
    const several = await found([['lo', 'default'], ['red', 'red'], ['blue', 'blue']].map(([port, vrf]) => ({
        device: 'leaf-01', interface: port, vrf })));
    assert.equal(several.match(/→/g).length, 3);
    assert.doesNotMatch(several, /No results found/);
    assert.match(await found([{ device: 'leaf-01', interface: 'lo', vrf: 'default', snapshot_status: 'stale' },
        { device: 'leaf-02', interface: 'lo', vrf: 'default' }]), /→ leaf-02, leaf-01 \(stale\) , lo default/);
    const none = await found([]);
    assert.doesNotMatch(none, /Switch Address/);
    assert.match(none, /No results found/);
});

test('the CSV of a list that was cut has the whole list, or says that it has not', async () => {
    const take = (start, end) => page.slice(page.indexOf(start), page.indexOf(end, page.indexOf(start)));
    const element = value => ({ value, innerHTML: '', textContent: '' });
    const run = async (answers) => {
        const asked = [], alerts = [], fields = {}, saved = [];
        const ctx = vm.createContext({
            document: { getElementById: name => (fields[name] ??= element('')), createElement: () => ({ click() {} }) },
            beginRequest: () => 1, isCurrentRequest: () => true, getSelectedDeviceName: () => '', renderDataWarnings: () => '',
            escapeHtml: String, attachSortHandlers() {}, alert: text => alerts.push(text), nfaCSV: text => saved.push(text),
            URL: { createObjectURL: () => '', revokeObjectURL() {} },
            apiFetchJson: async url => { asked.push(url); return answers(url); },
        });
        vm.runInContext(`let currentMacData = [], currentArpData = []; ${take('let wholeList =', '\n')}
            ${take('async function loadMacTable(', '// ============ ARP TABLE')} ${take('async function loadArpTable(', '// ============ VTEP TABLE')}
            ${take('function csvCell(', '// Enter key support')}`, ctx);
        await vm.runInContext("loadMacTable().then(() => exportTable('mac')).then(loadArpTable).then(() => exportTable('arp'))", ctx);
        return { asked, alerts, rows: saved.map(text => text.trim().split('\n').slice(1).map(row => row.split(',')[1])) };
    };
    const list = count => Array.from({ length: count }, (_, i) => ({ device: 'leaf-1', mac: 'm' + i, ip: 'a' + i, interface: i === 1 ? 'vxlan1' : 'swp1' }));
    const cut = url => ({ success: true, entries: list(url.endsWith('&all=1') ? 5 : 3), total: 5, truncated: !url.endsWith('&all=1') });
    let seen = await run(cut);
    assert.deepEqual(seen.asked.map(url => url.replace('search-api.sh?action=search-cached-', '')), ['mac', 'mac&all=1', 'arp', 'arp&all=1']);
    assert.deepEqual(seen.rows, [['"m0"', '"m2"', '"m3"', '"m4"'], ['"a0"', '"a1"', '"a2"', '"a3"', '"a4"']]);
    // A list that was not cut is not asked for again
    seen = await run(url => ({ ...cut(url), truncated: false }));
    assert.equal(seen.asked.length, 2);
    assert.deepEqual(seen.rows.map(rows => rows.length), [2, 3]);
    seen = await run(url => (url.endsWith('&all=1') ? { success: false, error: 'busy' } : cut(url)));
    assert.deepEqual([seen.rows, seen.alerts], [[], Array(2).fill('The whole list could not be loaded, nothing was saved: busy')]);
    // A table that is cleared, or replaced by that of another switch, takes its list with it
    assert.match(take('function invalidateTabData(', '\n        }\n'), /wholeList\[tab\] = null;/);
});

test('a MAC address behind a tunnel is not on the switch, whatever the tunnel is called', () => {
    // One VXLAN device for each VNI, "vni10", and EVPN multihoming without a far end: every switch seemed to have the host
    const rows = [{ interface: 'bond1' }, { interface: 'vxlan48' }, { interface: 'vni10' }, { interface: 'tunnel7', remote: true }, { interface: 'tunnel7', remote_vtep: '192.0.2.4' }, {}];
    const tab = vm.runInNewContext('rows => rows' + page.match(/const localRows = list => list(\s*\.filter\(.*\))\n/)[1]);
    const all = vm.runInNewContext(page.match(/const filterMac = (\(entries\) => [\s\S]*?\n {16}\}\));/)[1].replace(/;$/, ''));
    for (const filter of [tab, all]) assert.deepEqual([...filter(rows)], [rows[0], rows[5]]);
});

test('a filter on a list that was cut says that it did not look at all of it', () => {
    // "0 of 500 loaded rows match", and the host was row 1,204 of 1,965
    const rows = ['leaf-1 10.0.0.1', 'leaf-1 10.0.0.2'].map(textContent => ({ textContent, style: {} })), count = { textContent: '2 displayed of 1965 API entries' }, input = { value: '10.0.9.9' };
    const table = { dataset: {}, querySelectorAll: () => rows };
    const ctx = vm.createContext({ tabResultConfigs: { arp: { search: 's', results: 'r', count: 'c' } }, wholeList: { arp: () => [] },
        document: { getElementById: id => ({ s: input, c: count, r: { querySelectorAll: () => [table] } }[id]) } });
    vm.runInContext(page.slice(page.indexOf('function applyLiveFilter('), page.indexOf('Object.keys(tabResultConfigs).forEach(tab => {', page.indexOf('function applyLiveFilter('))), ctx);
    ctx.applyLiveFilter('arp');
    assert.equal(count.textContent, '0 of the first 2 rows match. Enter searches the whole list');
    ctx.wholeList.arp = null;
    input.value = '10.0.0.2';
    ctx.applyLiveFilter('arp');
    assert.equal(count.textContent, '1 of 2 loaded rows match filter');
    input.value = '';
    ctx.applyLiveFilter('arp');
    assert.equal(count.textContent, '2 displayed of 1965 API entries');
});
