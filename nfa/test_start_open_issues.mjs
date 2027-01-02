// The open issues of the start page: what is counted, and where a line leads.
//
// A switch that did not answer made 31 of them: itself, "no information" for
// each of its ports, and every report that lacked it. A deploy made one per
// switch for a day. The breakdown came up on hover only, and a click scrolled.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const page = readFileSync(new URL('../html/start.html', import.meta.url), 'utf8');
const cut = (from, to) => page.slice(page.indexOf(from), page.indexOf(to, page.indexOf(from)));
const code = cut('        const REPORT_PAGES = {', '        // Calculate overall network stats with real-time data')
    + cut('        function summarizeAssetsReport(', '        async function fetchAssetsSummary(')
    + cut('        function validLldpCalendarParts(', '        // A rounded 100.0% must never');

function shell() {
    const box = { open: false, id: 'critical-issues-container', closest: () => null, focus() { box.focused = true; }, setAttribute(name, value) { box[name] = value; }, classList: { contains: () => box.open, toggle(name, on) { box.open = on; } }, contains: target => target !== 'elsewhere' && !target.elsewhere };
    const tooltip = { innerHTML: '' }, on = {};
    const context = vm.createContext({ document: {
        getElementById: id => (id === 'critical-tooltip' ? tooltip : box), addEventListener: (name, run) => { on[name] = run; } } });
    vm.runInContext(code, context);
    return { context, tooltip, box, click: target => on.click({ target }), press: (target, key) => on.keydown({ target, key, preventDefault() {} }) };
}

// A fabric of ten switches with 32 ports each, of which these do not answer
function reports(silent = [], more = {}, size = 10) {
    const names = Array.from({ length: size }, (_, i) => `leaf-${i + 1}`);
    const { context } = shell();
    const assetsData = context.summarizeAssetsReport('Created on 2026-12-29 10-00-00\nDEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n'
        + names.map(name => `${name} 192.0.2.1 aa S M R up ${silent.includes(name) ? 'UNREACHABLE' : 'OK'} now`).join('\n'), size);
    const lldpData = context.summarizeLldpReport('Created on 2026-12-29 10-00-00\n' + names.map(name =>
        `======= ${name} =======\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n` + Array.from({ length: 18 }, (_, i) =>
            `swp${i} ${silent.includes(name) ? 'No-Info x y None None N/A' : 'Pass x y x y UP'}`).join('\n')).join('\n'));
    const report = (more = {}) => ({ coverageExpected: size, coverageCurrent: size - silent.length, coveragePartial: silent.length > 0, ...more });
    const data = { assetsData, lldpData, bgpData: report(), evpnMhData: report(), opticalData: report({ unknown: 0 }), berData: report(),
        pfcData: report({ notReady: 0 }), flapData: report(), hardwareData: report({ unknown: 0 }), logData: report(), dupData: report(),
        routesData: { devicesExpected: 10, devicesReporting: 10 - silent.length, coveragePartial: silent.length > 0 },
        fabricCheckData: { devicesExpected: 10, devicesCovered: 10 - silent.length, coveragePartial: silent.length > 0 },
        unavailableDomainNames: [], pipelineNotCurrent: false, ...more };
    data.otherReports = { 'assets': assetsData, 'lldp': lldpData, 'bgp/evpn': data.bgpData, 'evpn-mh': data.evpnMhData, 'optical': data.opticalData,
        'ber': data.berData, 'pfc-ecn': data.pfcData, 'flap': data.flapData, 'hardware': data.hardwareData, 'log': data.logData,
        'config-drift': { coveragePartial: false, changed24h: 24 }, 'routes': data.routesData, 'fabric-check': data.fabricCheckData };
    return data;
}
const count = data => { const { context } = shell(); const issues = context.openIssues(data);
    return Object.fromEntries(issues.filter(row => row.count).map(row => [row.source, row.count])); };

test('a switch that does not answer is one issue', () => {
    assert.deepEqual(count(reports()), {});
    assert.deepEqual(count(reports(['leaf-7'])), { 'Assets Failed': 1 });
    assert.deepEqual(count(reports(['leaf-7', 'leaf-8'])), { 'Assets Failed': 2 });
});

test('what has another reason is still counted beside it', () => {
    const silent = ['leaf-7'];
    // Two switches are missing in the log report, one of them answers
    assert.deepEqual(count(reports(silent, { logData: { coverageExpected: 10, coverageCurrent: 8, coveragePartial: true } })),
        { 'Assets Failed': 1, 'Partial Analyses': 1 });
    assert.deepEqual(count(reports(silent, { opticalData: { coverageExpected: 10, coverageCurrent: 9, coveragePartial: true, unknown: 3 } })),
        { 'Assets Failed': 1, 'Optical Unknown': 3, 'Partial Analyses': 1 });
    // Every switch answered, and one of them only half
    assert.deepEqual(count(reports([], { dupData: { coverageExpected: 10, coverageCurrent: 10, coveragePartial: true } })), { 'Duplicate Coverage Partial': 1 });
    const data = reports(silent);
    data.lldpData.noInfoByDevice['leaf-1'] = 2;
    assert.deepEqual(count(data), { 'Assets Failed': 1, 'LLDP No Information': 2 });
});

// With one silent switch the percentage was that of Assets and LLDP alone: 99% with half of the hardware critical
test('the health goes on measuring when a switch does not answer', () => {
    const health = (data, devices = 9) => {
        const { context } = shell();
        const figures = { bgpData: { totalNeighbors: 100 }, evpnMhData: { total: 10 }, opticalData: { totalPorts: 100 }, berData: { totalPorts: 100 },
            flapData: { totalPorts: 100 }, hardwareData: { totalDevices: devices } };
        for (const [name, numbers] of Object.entries(figures)) data[name] = { ...numbers, ...data[name] };
        Object.assign(context, data, { blockingAnalysisProblems: false, criticalOnlyCount: 1 });
        return vm.runInContext('(() => {' + cut('            const healthDomains = [];', '            // Update dashboard stats') + 'return overallHealth; })()', context);
    };
    const silent = ['leaf-7'], partial = more => ({ coverageExpected: 10, coverageCurrent: 9, coveragePartial: true, ...more });
    assert.equal(health(reports()), 99);
    // 9 of 10 switches answer, in seven of the eight; LLDP: none failed
    assert.equal(health(reports(silent)), 91);
    assert.equal(health(reports(silent, { hardwareData: partial({ unknown: 0, critical: 9 }) })), 80);
    assert.equal(health(reports(silent, { hardwareData: partial({ unknown: 0, critical: 9 }), bgpData: partial({ critical: 100 }) })), 68);
    // A report that lacks a switch which does answer is left out as before, and so is one that says nothing of its coverage
    assert.equal(health(reports(silent, { bgpData: { coverageExpected: 10, coverageCurrent: 8, coveragePartial: true, critical: 100 } })), 91);
    assert.equal(health(reports([], { bgpData: partial({ critical: 100 }) })), 99);
    assert.equal(health(reports(silent, { flapData: { coveragePartial: true, critical: 100 } })), 91);
});

// The others were healthy, and the figure said 96% with 3 of 10 switches silent and 90% with 8 of 10
test('switches that do not answer are not healthy', () => {
    const figure = (size, silent) => {
        const names = Array.from({ length: silent }, (_, i) => `leaf-${i + 1}`);
        const data = reports(names, {}, size);
        const { context } = shell();
        for (const [name, numbers] of Object.entries({ bgpData: { totalNeighbors: 100 }, evpnMhData: { total: 10 }, opticalData: { totalPorts: 100 },
            berData: { totalPorts: 100 }, flapData: { totalPorts: 100 }, hardwareData: { totalDevices: size - silent } })) data[name] = { ...numbers, ...data[name] };
        Object.assign(context, data, { blockingAnalysisProblems: false, criticalOnlyCount: 1 });
        return vm.runInContext('(() => {' + cut('            const healthDomains = [];', '            // Update dashboard stats') + 'return overallHealth; })()', context);
    };
    assert.deepEqual([figure(10, 3), figure(10, 8), figure(55, 1), figure(55, 0)], [73, 30, 98, 99]);
});

// The list of issues alone told of both: the row of Fabric Check read 0, 0, 0 and was green
test('a port without its VLAN and a broken MLAG pair have a card', () => {
    const cards = (fabric, mlag) => {
        const shown = {}, box = {};
        const context = vm.createContext({ document: { getElementById: () => box }, fabricCheckData: fabric, evpnMhData: mlag,
            dashboardMetric: (_data, value) => value, updateDashboardCard: (id, value) => { shown[id] = value ?? 'N/A'; },
            setDashboardProblemSeverity: (id, _data, critical, warning) => { shown[id] += critical ? ' red' : warning ? ' orange' : ''; } });
        vm.runInContext(cut('                // Where no switch has a bridge nothing was compared', '                // Calculate overall network statistics')
            + cut('                // MLAG has its own card where switches run it', "                updateDashboardCard('optical-total',"), context);
        return [shown['fc-vlans-missing'], box.hidden ? '' : shown['mlag-problems']];
    };
    assert.deepEqual(cards({ vlansCompared: 340, vlansMissing: 2 }, { mlagPairs: 1, mlagCritical: 1, mlagWarning: 0 }), ['2 red', '1 red']);
    assert.deepEqual(cards({ vlansCompared: 340, vlansMissing: 0 }, { mlagPairs: 3, mlagCritical: 0, mlagWarning: 2 }), ['0', '2 orange']);
    assert.deepEqual(cards({ vlansCompared: 0, vlansMissing: 0 }, { mlagPairs: 0, mlagCritical: 0, mlagWarning: 0 }), ['N/A', '']);
});

// lldpd of one leaf in the lab was stopped: 24 more open issues, 20 of its ports and the four of the spines
test('a switch that answers without its LLDP is one issue, with its name', () => {
    const { context } = shell(), head = 'Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n';
    const block = (name, ...rows) => `======= ${name} =======\n${head}${rows.join('\n')}\n`;
    const lldp = (...blocks) => context.summarizeLldpReport('Created on 2026-12-29 10-00-00\n' + blocks.join(''));
    const leaf = block('Leaf-1', ...Array.from({ length: 20 }, (_, i) => `swp${i} No-Info host-${i} eth0 None None N/A`));
    const issue = lldpData => { const row = context.openIssues(reports([], { lldpData })).find(issue => issue.source === 'LLDP No Information'); return [row.count, [...row.names]]; };
    const spine = more => block('spine-1', 'swp1 No-Info leaf-1 swp0 None None UP', 'swp2 Pass leaf-2 swp0 leaf-2 swp0 UP', ...more);
    let data = lldp(leaf, spine([]));
    assert.deepEqual([data.noInfo, issue(data)], [21, [1, ['Leaf-1']]]);
    // A port of its own that misses another neighbor counts, and so do ports of a switch that was read
    data = lldp(leaf, spine(['swp3 No-Info leaf-3 swp0 None None UP', 'swp4 No-Info leaf-4 swp0 None None UP']));
    assert.deepEqual(issue(data), [3, ['Leaf-1']]);
    data = lldp(block('leaf-1', 'swp1 No-Info a b None None UP', 'swp2 No-Info c d None None N/A'));
    assert.deepEqual(issue(data), [2, []]);
    // One that does not answer at all is that already
    assert.deepEqual(count(reports(['leaf-1'])), { 'Assets Failed': 1 });
});

// A server port with BPDU guard that no plan names: health 100 %, no issue, and CRITICAL on the Timeline
test('a port that the switch has shut and that no plan names is an issue', async () => {
    const text = 'Created on 2026-12-29 10-00-00\n======= Leaf-1 =======\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\nswp1 Fail x y None None DOWN\nswp2 Pass x y x y UP';
    const shut = (port, why, now = 'critical') => ({ [`port ${port}`]: { severity: 'critical', text: `${port} was shut by the switch: ${why}`, now } });
    const issue = async (hosts, answer = {}) => {
        const { context } = shell();
        Object.assign(context, { noCacheUrl: path => path, dashboardPipelineState: null, console, fetchImmutablePipelineInput: async () => text,
            fetch: async path => { assert.equal(path, 'monitor-results/open-port-shut.json'); return { ok: true, json: async () => ({ version: 1, kinds: ['port'], hosts }), ...answer }; } });
        vm.runInContext(cut('        async function shutPortsOutsideThePlan(', '        function validLldpCalendarParts(')
            + cut('        async function fetchRawDataSummary(', '        // The pages the issues are read on'), context);
        const row = context.openIssues(reports([], { lldpData: await context.fetchRawDataSummary('lldp', { manifestValid: true }) }))
            .find(row => row.source === 'Ports Shut by the Switch');
        return [row.count, row.critical, [...row.names], row.page];
    };
    const none = [0, true, [], 'timeline.html#30d'];           // shut eight days ago, it was not on a Timeline of seven
    assert.deepEqual(await issue({ 'Leaf-1': { ...shut('swp1', 'BPDU guard'), ...shut('swp25', 'BPDU guard') }, 'leaf-2': { ...shut('swp2', 'link flap protection'), ...shut('swp3', 'MLAG', null) } }),
        [2, true, ['Leaf-1 swp25: BPDU guard', 'leaf-2 swp2: link flap protection'], 'timeline.html#30d']);       // swp1 is a failed row of LLDP, swp3 was not seen in this scan
    assert.deepEqual(await issue({ 'Leaf-1': {} }), none);
    assert.deepEqual(await issue({}, { ok: false }), none);                                                    // before the first analysis
    assert.deepEqual(await issue({}, { json: async () => { throw new Error('half a file'); } }), none);
});

test('a deploy is no issue, a broken pair of MLAG switches is one', () => {
    const data = reports([], { evpnMhData: { mlagCritical: 1, mlagWarning: 2 } });
    assert.deepEqual(count(data), { 'MLAG Critical': 1, 'MLAG Warning': 2 });
    const { context } = shell();
    assert.ok(!context.openIssues(data).some(row => /drift/i.test(row.source)));
    assert.equal(context.openIssues(data).find(row => row.source === 'MLAG Critical').critical, true);
});

test('a number says which sessions, pairs, ports, switches or addresses it counts', () => {
    const { context } = shell(), reader = vm.createContext({});
    vm.runInContext(cut('        function formatFlapStabilityPercent(', '        // JSON-first dashboard reads') + cut('        function summaryJsonNumber(', '        async function fetchDashboardSummaryJson('), reader);
    const current = { collection_status: 'current', coverage_expected: 10, coverage_current: 10 };
    const names = (domain, key, payload, source) => {
        const row = context.openIssues(reports([], { [key]: reader.summaryDataFromDomainJson(domain, { ...current, ...payload }) })).find(row => row.source === source);
        return [row.count, ...row.names];
    };
    const sessions = n => Array.from({ length: n }, (_, i) => `leaf-${i + 1} → spine-1(swp${i})`);
    const bgp = { total_devices: 10, total_neighbors: 90, established_neighbors: 80, problem_neighbors: 10, warning_neighbors: 2, critical_neighbors: 8 };
    const named = { ...bgp, critical_names: sessions(8), warning_names: sessions(1) };
    assert.deepEqual(names('bgp', 'bgpData', named, 'BGP Critical'), [8, ...sessions(5), 'and 3 more']);
    assert.deepEqual(names('bgp', 'bgpData', named, 'BGP Warning'), [2, ...sessions(1)]);     // two address families of one session
    // "and 7 more" stood beside 24: with IPv4 and EVPN a session counts twice, and of 570 leaves the summary names 500
    assert.deepEqual(names('bgp', 'bgpData', { ...named, critical_neighbors: 24, critical_names: sessions(12) }, 'BGP Critical'), [24, ...sessions(5), 'and more']);
    assert.deepEqual(names('bgp', 'bgpData', bgp, 'BGP Critical'), [8]);                      // written by an earlier version
    const storm = { switches: { 'leaf-1': 8, 'leaf-2': 4 }, sessions: 12, rate: 60, severity: 'warning' };
    assert.deepEqual([names('bgp', 'bgpData', { ...bgp, update_storms: storm }, 'BGP Update Storms'), names('bgp', 'bgpData', { ...bgp, update_storms: null }, 'BGP Update Storms')],
        [[2, 'leaf-1', 'leaf-2'], [0]]);
    assert.deepEqual(names('bgp', 'bgpData', { ...bgp, update_storms: { ...storm, source: { routes: [['172.31.79.0/31', 'leaf-6'], ['10.0.0.0/31', 'leaf-7']], count: 9 } } }, 'BGP Update Storms'),
        [2, '172.31.79.0/31 from leaf-6', 'leaf-1', 'leaf-2']);
    const ports = { total_ports: 9, excellent: 8, good: 0, warning: 0, critical: 1, down: 0, unplugged: 0, unknown: 0 };
    for (const [domain, source] of [['optical', 'Optical'], ['ber', 'BER']]) {
        assert.deepEqual(names(domain, domain + 'Data', { ...ports, critical_names: ['leaf-1 swp3'] }, source + ' Critical'), [1, 'leaf-1 swp3']);
        assert.deepEqual(names(domain, domain + 'Data', { ...ports, critical: 0, warning: 1, warning_names: ['leaf-1 swp4'] }, source + ' Warning'), [1, 'leaf-1 swp4']);
    }
    const flaps = { total_ports: 9, critical_ports: 1, warning_ports: 1, critical_names: ['leaf-1 swp5'], warning_names: ['leaf-1 swp6'] };
    assert.deepEqual(names('flap', 'flapData', flaps, 'Link Flap Critical'), [1, 'leaf-1 swp5']);
    assert.deepEqual(names('flap', 'flapData', flaps, 'Link Flap Warning'), [1, 'leaf-1 swp6']);
    const broken = { total_devices: 10, critical: 1, critical_devices: ['leaf-4'], warning: 1, warning_devices: ['leaf-5'] };
    assert.deepEqual(names('hardware', 'hardwareData', broken, 'Hardware Critical'), [1, 'leaf-4']);
    assert.deepEqual(names('hardware', 'hardwareData', broken, 'Hardware Warning'), [1, 'leaf-5']);
    const segments = { total_es: 1, healthy_es: 1, inactive_es: 0, bypass_es: 0, bypass_issue_es: 0, critical_es: 0, warning_es: 0, inconsistent_es: 0, orphan_es: 0,
        mlag_critical: 1, mlag_warning: 1, mlag_open: [{ switches: ['leaf-1', 'leaf-2'], severity: 'critical' }, { switches: ['leaf-3', 'leaf-4'], severity: 'warning' }] };
    assert.deepEqual(names('evpn-mh', 'evpnMhData', segments, 'MLAG Critical'), [1, 'leaf-1 / leaf-2']);
    assert.deepEqual(names('evpn-mh', 'evpnMhData', segments, 'MLAG Warning'), [1, 'leaf-3 / leaf-4']);
    assert.deepEqual(names('duplicate', 'dupData', { confirmed_ip_active: 1, active_ips: ['192.0.2.7 in VLAN 10'] }, 'Active IP Duplicates'), [1, '192.0.2.7 in VLAN 10']);

    // The cables from their report, and the switches whose lines the logs count
    const head = 'Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status';
    const lldpData = context.summarizeLldpReport(`Created on 2026-12-29 10-00-00\n======= leaf-1 =======\n${head}\nswp1 Fail x y None None DOWN\nswp2 Fail x y z y UP\nswp3 Pass x y x y UP\n`
        + `======= leaf-2 =======\n${head}\nNone Fail x y None None UP`);
    const logData = { critical: 1, error: 3, warning: 0, deviceCounts: { 'leaf-1': { critical: 1, error: 1, warning: 0 }, 'leaf-2': { critical: 0, error: 2, warning: 0 } } };
    const rows = Object.fromEntries(context.openIssues(reports([], { lldpData, logData })).map(row => [row.source, [row.count, ...row.names]]));
    assert.deepEqual([rows['LLDP Failed Ports'], rows['LLDP Warning Ports']], [[2, 'leaf-1 swp1', 'leaf-2 to x'], [1, 'leaf-1 swp2']]);
    assert.deepEqual([rows['Log Critical'], rows['Log Error'], rows['Log Warning']], [[1, 'leaf-1'], [3, 'leaf-1', 'leaf-2'], [0]]);
    // A line of many switches does not hide who wrote another one
    Object.assign(logData, { sharedLines: [{ severity: 'error', devices: 47, message: 'rsyslogd: no server' }], otherWriters: { critical: ['leaf-1'], error: ['leaf-2'], warning: [] } });
    const names2 = Object.fromEntries(context.openIssues(reports([], { lldpData, logData })).map(row => [row.source, [...row.names]]));
    assert.deepEqual([names2['Log Critical'], names2['Log Error']], [['leaf-1'], ['47 switches: rsyslogd: no server', 'leaf-2']]);
});

test('segments of which one switch was not read leave the card its numbers', () => {
    const context = vm.createContext({});
    vm.runInContext(cut('        function summaryJsonNumber(', '        async function fetchDashboardSummaryJson('), context);
    const counts = { total_es: 30, healthy_es: 10, inactive_es: 0, bypass_es: 0, bypass_issue_es: 0, critical_es: 0, warning_es: 0,
        inconsistent_es: 0, orphan_es: 0, collection_status: 'partial', coverage_expected: 10, coverage_current: 9 };
    const read = more => context.summaryDataFromDomainJson('evpn-mh', { ...counts, ...more });
    assert.equal(read({ partial_es: 20 }).healthy, 10);
    assert.equal(read({ healthy_es: 30 }).healthy, 30);            // a report of an earlier version
    assert.equal(read({}), null);
});

test('routes that are back are no open issue, and the card stays yellow for the day', () => {
    const { context } = shell(), reader = vm.createContext({});
    vm.runInContext(cut('        function summaryJsonNumber(', '        async function fetchDashboardSummaryJson('), reader);
    const summary = { collection_status: 'current', devices_expected: 10, devices_reporting: 10, devices_stale: 0, devices_missing: 0,
        total_routes: 90, vrf_count: 3, route_drops_24h: 3, vrfs_disappeared_24h: 1 };
    const issue = more => {
        const routesData = reader.summaryDataFromDomainJson('routes', { ...summary, ...more });
        const found = context.openIssues(reports([], { routesData })).find(row => row.source === 'Route Anomalies');
        return [found.count, [...found.names], found.critical, routesData.anomalies24h];
    };
    const lost = [1, 2].map(number => ({ device: `leaf-${number}`, vrf: 'red', kind: 'bgp-lost' }));
    assert.deepEqual(issue({ route_drops_open: 2, vrfs_disappeared_open: 0, open_losses: lost }), [2, ['leaf-1 red', 'leaf-2 red'], true, 4]);
    assert.deepEqual(issue({ route_drops_open: 0, vrfs_disappeared_open: 0, open_losses: [] }), [0, [], true, 4]);
    assert.equal(issue({})[0], 4);              // written by an earlier version, before the first scan of this one
    assert.match(page, /'routes-anomalies', routesData, routesData\.openLosses, routesData\.anomalies24h/);
});

test('every finding of Fabric Check is counted', () => {
    const { context } = shell(), reader = vm.createContext({});
    vm.runInContext(cut('        function summaryJsonNumber(', '        async function fetchDashboardSummaryJson('), reader);
    const kinds = ['mtu_mismatches', 'speed_mismatches', 'fec_mismatches', 'autoneg_mismatches', 'config_mtu_mismatches', 'vlans_missing', 'maintenance_modes', 'configs_disagree', 'not_as_configured_critical'];
    const summary = { collection_status: 'current', devices_expected: 10, devices_covered: 10, links_checked: 9, findings_total: 46, not_as_configured: 10,
        ...Object.fromEntries(kinds.map((kind, index) => [kind, index + 1])) };
    const issues = context.openIssues(reports([], { fabricCheckData: reader.summaryDataFromDomainJson('fabric-check', summary) })).filter(row => row.count);
    assert.deepEqual(Array.from(issues, row => [row.source, row.count, row.critical]), [['MTU Mismatches', 1, true], ['Speed Mismatches', 2, true], ['FEC Mismatches', 3, true],
        ['Autoneg Mismatches', 4, false], ['Config vs Running MTU', 5, false], ['Ports without their VLAN', 6, true], ['Maintenance Mode', 7, false], ['Configurations Disagree', 8, true],
        ['Not as Configured Critical', 9, true], ['Not as Configured Warning', 1, false]]);
    assert.ok(issues.every(row => row.page === 'monitor-results/fabric-check-analysis.html'));
    const ends = [['leaf-1', 'swp1'], ['leaf-2', 'swp2']], open_checks = [...['mtu', 'speed', 'fec', 'autoneg'].map(kind => [kind + '-mismatch', ends]), ['config-mtu-mismatch', [['leaf-3', 'swp3']]], ['maintenance-mode', [['spine-3', 'all-protocols']]]], disagreements = [['leaf-3', 'VNI 100102 gateway', 'VNI 100102: ...']],
        own_faults = [['address-missing', 'leaf-3', 'vlan102 10.15.50.1/24', 'critical', ''], ['not-saved', 'leaf-4', 'startup.yaml', 'warning', '']];
    const named = context.openIssues(reports([], { fabricCheckData: reader.summaryDataFromDomainJson('fabric-check', { ...summary, open_checks, disagreements, own_faults }) })).filter(row => row.count);
    assert.deepEqual(Array.from(named, row => row.names.join()), [...Array(4).fill('leaf-1 swp1 ↔ leaf-2 swp2'), 'leaf-3 swp3', '', 'spine-3 all-protocols', 'leaf-3 VNI 100102 gateway', 'leaf-3 vlan102 10.15.50.1/24', 'leaf-4 startup.yaml']);
});

test('a port without its VLAN is an issue that names the port', () => {
    const { context } = shell(), reader = vm.createContext({});
    vm.runInContext(cut('        function summaryJsonNumber(', '        async function fetchDashboardSummaryJson('), reader);
    const summary = { collection_status: 'current', devices_expected: 10, devices_covered: 10, links_checked: 4, mtu_mismatches: 0, links_mtu_compared: 4,
        speed_mismatches: 0, links_speed_compared: 4, config_mtu_mismatches: 0, ports_config_compared: 0, findings_total: 2, vlans_missing: 2 };
    const issue = more => context.openIssues(reports([], { fabricCheckData: reader.summaryDataFromDomainJson('fabric-check', { ...summary, ...more }) }))
        .find(row => row.source === 'Ports without their VLAN');
    const found = issue({ open_checks: [['mtu-mismatch', [['leaf-1', 'swp1'], ['leaf-2', 'swp1']]], ['vlan-missing', [['leaf-2', 'swp21']]], ['vlan-missing', [['leaf-3', 'bond1']]]] });
    assert.deepEqual([found.count, found.critical, [...found.names], found.page],
        [2, true, ['leaf-2 swp21', 'leaf-3 bond1'], 'monitor-results/fabric-check-analysis.html']);
    assert.equal(issue({ vlans_missing: undefined }).count, 0);         // written by an earlier version
});

test('a line that many switches wrote is one issue with its text', () => {
    const { context } = shell(), line = 'rsyslogd[1]: remote server at 192.0.2.50:514 seems to have closed connection. ' + 'x'.repeat(90);
    const logData = { critical: 2, error: 110, warning: 3, issues: { critical: 2, error: 2, warning: 3 },
        sharedLines: [{ severity: 'error', devices: 55, message: line }] };
    const issues = context.openIssues(reports([], { logData }));
    const row = source => { const { count, names } = issues.find(row => row.source === source); return [count, [...names]]; };
    assert.deepEqual([row('Log Critical'), row('Log Error'), row('Log Warning')], [[2, []], [2, [`55 switches: ${line.slice(0, 80)}…`]], [3, []]]);
    // Written by an earlier version
    assert.deepEqual(count(reports([], { logData: { critical: 0, error: 7, warning: 1 } })), { 'Log Error': 7, 'Log Warning': 1 });
});

test('a loop is one issue with its VLANs and switches', () => {
    const { context } = shell(), reader = vm.createContext({});
    vm.runInContext(cut('        function summaryJsonNumber(', '        async function fetchDashboardSummaryJson('), reader);
    const summary = { collection_status: 'current', coverage_partial: false, confirmed_ip_active: 0, ip_quiesced: 0, confirmed_mac_total: 0,
        coverage_expected: 10, coverage_current: 10, coverage_failures: 0 };
    const issue = more => context.openIssues(reports([], { dupData: reader.summaryDataFromDomainJson('duplicate', { ...summary, ...more }) }))
        .find(row => row.source === 'Possible Loops');
    const found = issue({ possible_loops: 1, open_loops: [{ switches: ['leaf-1', 'leaf-2'], vlans: ['VLAN 100', 'VLAN 200'], macs: 60 }] });
    assert.deepEqual([found.count, found.critical, [...found.names], found.page],
        [1, true, ['VLAN 100, VLAN 200 between leaf-1 and leaf-2'], 'monitor-results/duplicate-analysis.html']);
    assert.equal(issue({}).count, 0);           // written by an earlier version
    // 13 MACs at two pairs of ports
    const macs = context.openIssues(reports([], { dupData: reader.summaryDataFromDomainJson('duplicate', { ...summary, confirmed_mac_total: 13, open_macs: [
        { places: [['leaf-3', 'swp20'], ['leaf-4', 'swp20']], vlans: ['VLAN 102'], macs: ['02:00:00:00:00:01'], count: 1 },
        { places: [['leaf-5', 'swp1'], ['leaf-6', 'swp2']], vlans: ['VLAN 102'], macs: ['02:00:00:00:00:02'], count: 12 }] }) })).find(row => row.source === 'Confirmed MAC Conflicts');
    assert.deepEqual([macs.count, macs.critical, [...macs.names]], [13, true, ['02:00:00:00:00:01 at leaf-3 swp20 and leaf-4 swp20', '02:00:00:00:00:02 (+11 more) at leaf-5 swp1 and leaf-6 swp2']]);
});

test('a switch with VNIs that reach no other switch is one issue, however many it lost', () => {
    const { context } = shell(), reader = vm.createContext({});
    vm.runInContext(cut('        function summaryJsonNumber(', '        async function fetchDashboardSummaryJson('), reader);
    const summary = { collection_status: 'current', coverage_expected: 10, coverage_current: 10, route_coverage: 'complete',
        total_vnis: 6, l2_vnis: 5, l3_vnis: 1, type2_routes: 4, type5_routes: 4 };
    const issue = more => context.openIssues(reports([], { evpnData: reader.summaryDataFromDomainJson('evpn', { ...summary, ...more }) }))
        .find(row => row.source === 'Switches with Isolated VNIs');
    const found = issue({ isolated_vnis: [{ device: 'leaf-3', vnis: [100102] }, { device: 'leaf-3', vnis: [100103] }, { device: 'leaf-4', vnis: [100102] }] });
    assert.deepEqual([found.count, found.critical, [...found.names], found.page],
        [2, true, ['leaf-3: 2 VNIs', 'leaf-4: 1 VNI'], 'monitor-results/bgp-analysis.html']);
    assert.equal(issue({}).count, 0);           // written by an earlier version
    assert.equal(context.openIssues(reports()).find(row => row.source === 'Switches with Isolated VNIs').count, 0);
});

test('every line leads to its page', () => {
    const { context, tooltip } = shell();
    const issues = context.openIssues(reports(['leaf-7'], { unavailableDomainNames: ['optical', 'duplicate'], berData: { critical: 3 } }));
    for (const { source, page: to } of issues) {
        if (/Analyses|Pipeline/.test(source)) assert.equal(to, '', source);
        else assert.match(to, /^(assets|lldp|timeline|monitor-results\/[a-z-]+)\.html(\?view=mlag|#30d)?$/, source);
    }
    assert.equal(issues.find(row => row.source === 'Config vs Running MTU').page, 'monitor-results/fabric-check-analysis.html');
    assert.equal(issues.find(row => row.source === 'Confirmed MAC Conflicts').page, 'monitor-results/duplicate-analysis.html');
    assert.deepEqual({ ...context.drawOpenIssues(issues) }, { criticalIssues: 6, criticalOnlyCount: 4 });
    assert.match(tooltip.innerHTML, /has-issues"><span class="source"><a href="monitor-results\/ber-analysis\.html">BER Critical<\/a><\/span><span class="count">3</);
    assert.match(tooltip.innerHTML, /Assets Failed<\/a> <span class="domains">\(<span>leaf-7<\/span>\)/);
    // What there is stands above the zeros, the critical part of it first
    assert.deepEqual([...tooltip.innerHTML.matchAll(/class="tooltip-row ([a-z-]*)"/g)].slice(0, 5).map(found => found[1]),
        ['has-issues', 'has-issues', 'is-warning', '', '']);
    assert.match(tooltip.innerHTML, /<span>Unavailable Analyses<\/span> <span class="domains">\(<a href="monitor-results\/optical-analysis\.html">optical<\/a>, <a/);
});

test('a switch that was never seen is no switch that failed', () => {
    const { context } = shell();
    const assetsData = context.summarizeAssetsReport('Created on 2026-12-29 10-00-00\nDEVICE-NAME IP ETH0-MAC SERIAL MODEL RELEASE UPTIME STATUS LAST-SEEN\n'
        + ['UNREACHABLE', 'NO-INFO', 'NO-INFO', 'OK', 'SSH-FAILED'].map((status, i) => `leaf-${i + 1} 192.0.2.1 aa S M R up ${status} now`).join('\n'), 5);
    const issues = context.openIssues(reports([], { assetsData }));
    const names = source => [...issues.find(row => row.source === source).names];
    assert.deepEqual([names('Assets Failed'), names('Assets No Information')], [['leaf-1', 'leaf-5'], ['leaf-2', 'leaf-3']]);
});

test('Overall Health says why it is not calculated', () => {
    const { context } = shell(), answered = true, manifest = {};
    for (const [state, reason] of [[{ marker: { status: 'collecting' }, manifest, answered }, 'a collection is running'],
        [{ marker: { status: 'stale' }, manifest, answered }, 'the last collection did not finish'], [{ manifest, answered }, 'the last collection is too old'],
        [{ manifest: null, answered }, 'no collection has finished yet'], [{ manifest: null, answered: false }, 'NFA does not answer']]) {
        assert.equal(context.whyNotCurrent(state), reason);
    }
});

test('a click opens the breakdown and leaves it open for its lines', () => {
    const { box, click, press } = shell(), inside = { closest: () => null }, link = { closest: () => ({}) };
    click(inside); assert.equal(box.open, true);
    click(link); assert.equal(box.open, true);
    click(inside); assert.equal(box.open, false);
    click(inside); click({ closest: () => null, elsewhere: true }); assert.equal(box.open, false);
    click({ closest: () => null, elsewhere: true }); assert.equal(box.open, false);
    // By keyboard too, and Enter on one of its lines follows the line
    press(box, 'Enter'); assert.deepEqual([box.open, box['aria-expanded']], [true, true]);
    press({ id: '' }, 'Enter'); press(box, 'Tab'); assert.equal(box.open, true);
    press(box, ' '); assert.deepEqual([box.open, box['aria-expanded']], [false, false]);
    press('a line of it', 'Escape'); assert.equal(box.focused, undefined);      // it is closed: the key is for somebody else
    press(box, 'Enter'); press({ id: '' }, 'Escape'); assert.deepEqual([box.open, box['aria-expanded'], box.focused], [false, false, true]);
});

test('the list of the open issues has room on its left at every width of the page', () => {
    const number = (rule, value) => Number(page.match(new RegExp(`\\n {8}\\${rule} \\{[^}]*?${value}`))[1]);
    const least = number('.stats-grid', 'minmax\\((\\d+)px'), gap = number('.stats-grid', 'gap: (\\d+)px'), list = number('.critical-tooltip', 'min-width: min\\((\\d+)px');
    const two = page.match(/@media \(min-width: (\d+)px\) and \(max-width: (\d+)px\) \{\s*\.stats-grid \{ grid-template-columns: repeat\(2, 1fr\)/) || [];
    for (let width = 320; width <= 1440; width++) for (const bar of [0, 17]) {
        const room = width - bar - 82;          // without the scroll bar and the paddings around the cards
        const columns = width >= two[1] && width <= two[2] ? 2 : Math.min(4, Math.floor((room + gap) / (least + gap)));
        const right = 41 + (room + gap) * (3 % columns + 1) / columns - gap;            // of the fourth card, where the list ends
        assert.ok(right >= Math.min(list, width - 60), `${width} pixels with a scroll bar of ${bar}: ${Math.round(list - right)} are missing`);
    }
});

// A hall that is being built: 300 cables of the plan that nobody has plugged yet were 300 failed ports, and red for weeks
test('what nobody has plugged yet is counted apart, and a server without LLDP is no issue', () => {
    const { context } = shell();
    const row = (port, status, neighbor, found, state) => `${port} ${status} ${neighbor} x ${found} ${found === 'None' ? 'None' : 'x'} ${state}`;
    const report = () => context.summarizeLldpReport(['Created on 2027-01-02 10-00-00', '======= leaf-1 =======', 'Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status',
        row('swp1', 'Pass', 'spine-1', 'spine-1', 'UP'), row('swp2', 'Fail', 'spine-2', 'None', 'DOWN'), row('swp3', 'Fail', 'srv-3', 'None', 'DOWN'), row('swp4', 'No-Info', 'srv-4', 'None', 'UP'),
        row('swp5', 'No-Info', 'leaf-2', 'None', 'UP'), row('swp6', 'Fail', 'srv-6', 'srv-7', 'UP')].join('\n'));
    const before = report();
    assert.deepEqual([before.failed, before.noInfo, before.neverConnected], [2, 2, 0]);
    const now = report();
    context.settlePlanLinks(now, { never_connected: { 'leaf-1': ['swp3', 'swp6'] }, without_lldp: { 'leaf-1': ['swp4', 'swp9'] } });
    assert.equal(now.neverPorts.join(), 'leaf-1 swp3');
    assert.match(page, /neverCard\.title = neverPorts\.slice\(0, 60\)/);
    assert.deepEqual([now.failed, now.failedPorts.join(), now.neverConnected, now.noInfo, now.noInfoByDevice['leaf-1'], now.warning, now.totalConnections], [1, 'leaf-1 swp2', 1, 2, 1, 1, 6]);
    // Not a word of it, as from a version before: counted as before
    const same = report();
    context.settlePlanLinks(same, {});
    assert.deepEqual([same.failed, same.noInfo, same.neverConnected], [2, 2, 0]);
});
