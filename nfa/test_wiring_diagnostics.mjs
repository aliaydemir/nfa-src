import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../html/wiring-report.js', import.meta.url), 'utf8');
const context = vm.createContext({});
vm.runInContext(source, context);
const { parseLLDPReportData: parse, determineLLDPStatus: status } = context;

test('Results and Matrix pass the selected port once through the correct shell', () => {
    const stored = new Map();
    const parent = {location: {pathname:'/index.html'}, document: {
        querySelector(selector) { return {click() { parent.clicked = selector; }}; }
    }};
    const ctx = vm.createContext({
        window: {}, parent, location: {},
        sessionStorage: {
            getItem: key => stored.get(key),
            setItem: (key, value) => stored.set(key, value),
            removeItem: key => stored.delete(key)
        }
    });
    vm.runInContext(source, ctx);
    const selection = { devices:['leaf-1'], card:'FAILED', focus:['leaf-1', 'swp1s2'] };
    for (const [to, file, tab] of [['matrix','matrix.html','matrix'], ['results','lldp.html','cable']]) {
        parent.location.pathname = '/index.html';
        ctx.openWiringPage(to, selection);
        assert.equal(parent.clicked, 'a.menu-item[href="' + file + '"]');
        const {expires, ...value} = ctx.takeWiringSelection(to);
        assert.deepEqual(JSON.parse(JSON.stringify(value)), selection);
        assert.equal(ctx.takeWiringSelection(to), null);
        parent.location.pathname = '/cable.html';
        ctx.openWiringPage(to, selection);
        assert.equal(parent.location.hash, tab);
        assert.equal(ctx.location.href, undefined);
        for (const bad of [{expires:0}, {focus:['leaf-1']}, {devices:[1]}]) {
            stored.set('nfa.wiring.' + to, JSON.stringify({...selection, expires, ...bad}));
            assert.equal(ctx.takeWiringSelection(to), null);
            assert.equal(stored.size, 0);
        }
    }
});

test('a port of a switch that was not read is not one without LLDP', () => {
    const health = portStatus => status({ lldpStatus: 'No-Info', localPort: 'swp1', expectedDevice: 'spine-1', expectedPort: 'swp1', portStatus }).health;
    for (const missing of ['N/A', '', undefined]) assert.equal(health(missing), 'Not read: no answer from the switch or its lldpd, or no such port');
    assert.equal(health('UP'), 'No LLDP Response Received');
    assert.equal(health('DOWN'), 'Local Port is DOWN');
});

test('a port that the switch does not have is no silence of the switch', () => {
    const report = 'Created on 2026-12-14 00-00-00\n=== leaf-a ===\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\nswp49s0 No-Info spine-1 swp1 None None N/A\n';
    const health = text => status(parse(text).find(c => c.localPort === 'swp49s0')).health;
    assert.equal(health(report), 'Not read: no answer from the switch or its lldpd, or no such port');
    assert.equal(health(report + 'swp49 Fail None None spine-1 swp1 UP\n'), 'The switch has no such port');
    assert.equal(health(report + '=== leaf-b ===\nPort Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\nswp49 Fail None None spine-1 swp1 UP\n'), health(report));
});

test('a neighbor that cannot be compared is not silence', () => {
    const health = (actualDevice, actualPort) => status({ lldpStatus: 'No-Info', localPort: 'swp1', expectedDevice: 'gpu-01', expectedPort: 'eth1', actualDevice, actualPort, portStatus: 'UP' }).health;
    assert.equal(health('None', 'None'), 'No LLDP Response Received');
    assert.equal(health('Unknown', 'Unknown'), 'The neighbor sends no name');
    assert.equal(health('gpu-01', 'Unknown'), 'The neighbor is the right one, its port has no interface name');
});

const header = 'Created on 2026-12-14 00-00-00\n=== leaf-a ===\n' +
    'Port Status Exp-Nbr Exp-Nbr-Port Act-Nbr Act-Nbr-Port Port-Status\n';
test('Results and Matrix share the same report, physical design index and CSV formatting', () => {
    for (const page of ['lldp.html', 'matrix.html']) {
        const html = fs.readFileSync(new URL('../html/' + page, import.meta.url), 'utf8');
        const script = html.indexOf('src="/wiring-report.js');
        assert.ok(script >= 0 && script < html.indexOf('parseLLDPReportData('), page);
    }
    const plan = { compute_tray_id: 'T2', shuffle_box_id: 'SB-01', cassette_id: 'C3', shuffle_port: 'A4' };
    const ctx = vm.createContext({});
    vm.runInContext(source, ctx);
    // Each page declares its own state after the shared classic script.
    vm.runInContext(`
        let allConnections = [], p2pIndex = new Map(), p2pDesign = null, p2pDesignStatus = 'ready';
        let deviceAliasMap = { 'leaf-a':'Switch-A' }, portAliasMap = { eth1:'M1' };
        let deviceAliasLc, deviceAliasRevLc, portAliasLc, portAliasRevLc;
        let p2pNamesOn = true, deviceLocations = { 'leaf-a':{rack:'R1',unit:'7'} }, shutPorts = { 'leaf-a':{swp2:'BPDU guard'} };
        rebuildAliasLc();
    `, ctx);
    const [link] = ctx.parseLLDPReportData(header + 'swp1 Pass gpu-01 eth1 gpu-01 eth1 UP');
    ctx.buildP2pIndex({connections: [{
        source_name:'Switch-A', source_port:'swp1', dest_name:'gpu-01', dest_port:'M1',
        sheet_name:'Cables', row_number:2, seq:'=1', ...plan
    }]});
    for (const end of [link, {localDevice:'gpu-01', localPort:'eth1'}]) {
        const entry = ctx.activeP2pDesignFor(end);
        for (const [field, label] of Object.entries(plan)) assert.equal(entry[field], label, field);
    }
    const [, csv] = ctx.buildLLDPCSV([link]).split('\r\n');
    assert.match(csv, /^Switch-A,R1,7,swp1,UP,gpu-01,,,M1,/);
    assert.ok(csv.endsWith(",Cables,2,'=1"));
    const down = ctx.parseLLDPReportData(header + 'swp2 Fail gpu-01 eth1 None None DOWN');
    assert.match(ctx.buildLLDPCSV(down), /,FAILED,"Local Port is DOWN, shut by the switch: BPDU guard",/);
});

test('scope honors exact inventory parentheses before trimming display punctuation', () => {
    const scope = fs.readFileSync(new URL('../html/lifecycle-scope.js', import.meta.url), 'utf8');
    const byName = new Map(['leaf-a(1)', 'leaf-a(1', 'leaf-b'].map(name => [name, name]));
    const add = vm.runInNewContext(scope.slice(scope.indexOf('function hostKey('),
        scope.indexOf('function hostsForRow(')) + '\naddKnownNames', {state: {byName}});
    for (const value of ['leaf-a(1)', 'LEAF-A(1):swp1', '(leaf-b)']) {
        const names = new Set();
        add(value, names);
        assert.deepEqual([...names], [value === '(leaf-b)' ? 'leaf-b' : 'leaf-a(1)']);
    }
});
test('completed empty collection is distinct from truncated results', () => {
    assert.equal(parse(header + '# NFA LLDP complete: 0 rows').length, 0);
    assert.throws(() => parse(header), /no port rows/);
    assert.throws(() => parse(header + 'swp1 Pass a p a p UP\n# NFA LLDP complete: 0 rows'), /marker/);
});
test('one collection marker belongs immediately after the Created timestamp', () => {
    const marker = '# NFA LLDP scan: ' + 'a'.repeat(32);
    const row = 'swp1 Pass a p a p UP';
    const tagged = header.replace('\n', '\n' + marker + '\n');
    assert.equal(parse(tagged + row).length, 1);
    assert.equal(parse(tagged + '# NFA LLDP complete: 0 rows').length, 0);
    assert.throws(() => parse(header + marker + '\n' + row));
    assert.throws(() => parse(tagged.replace(marker, marker.slice(0, -1)) + row));
});
test('multiple candidates are diagnostic text, never a device or a usable port', () => {
    for (const side of ['local', 'remote']) {
        const [row] = parse(header + 'swp1 Fail b p Ambiguous ' + side + '=b:p,c:q UP');
        assert.equal(row.actualDevice, null);
        assert.equal(row.actualPort, null);
        assert.equal(status(row).health, 'Ambiguous LLDP neighbors on ' + side + ' port: b:p, c:q');
    }
    const [legacy] = parse(header + 'swp1 Fail b p Ambiguous None UP');
    assert.match(status(legacy).health, /Ambiguous LLDP/);
});
