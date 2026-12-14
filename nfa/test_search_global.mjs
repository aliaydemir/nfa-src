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

async function search(term, { routes = [], arp = [], locations = [] }) {
    const output = { style: {} };
    const fields = { globalSearchInput: { value: term }, globalSearchResults: output };
    const ctx = vm.createContext({
        document: { getElementById: name => fields[name] },
        beginRequest: () => 1, isCurrentRequest: () => true,
        apiFetchJson: async url => {
            const args = new URL(url, 'https://test.invalid').searchParams;
            if (args.get('action') === 'search-cached-routes') {
                return { success: true, complete: true, vrf_routes: routes.length ? { red: routes } : {},
                    route_coverage: { red: { expected_device_count: routes.length } } };
            }
            const entries = args.get('action') === 'search-cached-arp' ? arp :
                args.get('search') === mac ? locations : [];
            return { success: true, entries };
        },
    });
    vm.runInContext(script, ctx);
    await ctx.globalSearch();
    assert.doesNotMatch(output.innerHTML, /Search failed|lookup unavailable/);
    return output.innerHTML.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');
}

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
        const text = await search(ip, { arp, locations });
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
